//go:build windows

package core

import (
	"context"
	"fmt"
	"net"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Windows 这一侧只做两件事：认出系统「移动热点」，然后把它的流量接过来。
//
// 热点本身归 Windows 管（设置 → 网络和 Internet → 移动热点），本程序既不
// 开也不关。ICS 给热点网段固定是 192.168.137.0/24，本机就是 .1——用它当
// 判据，比调 WinRT 问状态快两个数量级（纯内存查询，界面每 4 秒轮询也不疼）。

type windowsBackend struct{ baseDir string }

func newHotspotBackend(baseDir string) hotspotBackend { return windowsBackend{baseDir: baseDir} }

func (windowsBackend) Supported() bool { return true }

// SystemActive 找 ICS 热点网关。没有 192.168.137.x 的 up 网卡就认为热点没开。
func (windowsBackend) SystemActive() (hotspotNetInfo, bool) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return hotspotNetInfo{}, false
	}
	for _, ifc := range ifaces {
		if ifc.Flags&net.FlagUp == 0 {
			continue
		}
		addrs, err := ifc.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			ipnet, ok := a.(*net.IPNet)
			if !ok {
				continue
			}
			ip := ipnet.IP.To4()
			if ip == nil {
				continue
			}
			if ip[0] == 192 && ip[1] == 168 && ip[2] == 137 {
				return hotspotNetInfo{Adapter: ifc.Name, Gateway: ip}, true
			}
		}
	}
	return hotspotNetInfo{}, false
}

func (b windowsBackend) Attach(nat *natTable, info hotspotNetInfo, listenPort int) (redirector, error) {
	ifIdx, err := ifaceIndexForIP(info.Gateway)
	if err != nil {
		return nil, err
	}
	// 改写后的连接是"从热点网段连本机端口"，走的是入站规则。不放行的话
	// 客户端 SYN 会被防火墙静默丢掉，表现就是"连上了热点但打不开网页"。
	// 失败不阻塞：可能已经有规则，也可能用户自己管防火墙。
	_ = ensureFirewallRule(listenPort)

	poll := startClientPoll()
	red, err := startDivert(b.baseDir, nat, info.Gateway, ifIdx, listenPort, poll.Clients)
	if err != nil {
		poll.Close()
		return nil, err
	}
	return &windowsRedirector{divertRedirector: red, poll: poll}, nil
}

// windowsRedirector 在关闭接管时连带停掉设备数轮询。
type windowsRedirector struct {
	*divertRedirector
	poll *clientPoller
}

func (r *windowsRedirector) Close() error {
	r.poll.Close()
	return r.divertRedirector.Close()
}

// ifaceIndexForIP 按地址反查网卡索引。WinDivert 的过滤器只认索引。
func ifaceIndexForIP(ip net.IP) (uint32, error) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return 0, err
	}
	for _, ifc := range ifaces {
		addrs, err := ifc.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			ipnet, ok := a.(*net.IPNet)
			if !ok {
				continue
			}
			if ipnet.IP.Equal(ip) {
				return uint32(ifc.Index), nil
			}
		}
	}
	return 0, fmt.Errorf("找不到承载热点网关 %s 的网卡", ip)
}

// firewallRuleName 用纯英文：netsh 在中文控制台上对非 ASCII 参数容易乱码。
const firewallRuleName = "SteamBoostChain-Hotspot"

// ensureFirewallRule 幂等地放行热点监听端口（TCP 入站）。
func ensureFirewallRule(port int) error {
	show := exec.Command("netsh", "advfirewall", "firewall", "show", "rule",
		"name="+firewallRuleName)
	show.SysProcAttr = hiddenWindow()
	if err := show.Run(); err == nil {
		return nil // 已有同名规则
	}
	add := exec.Command("netsh", "advfirewall", "firewall", "add", "rule",
		"name="+firewallRuleName, "dir=in", "action=allow", "protocol=TCP",
		fmt.Sprintf("localport=%d", port))
	add.SysProcAttr = hiddenWindow()
	return add.Run()
}

// ---- 接入设备数 ----

// clientPoller 每 10 秒问一次 WinRT 已连接设备数。查这个只能走 WinRT（起一次
// PowerShell），所以必须缓存——页面每 4 秒刷状态，实时问会把机器拖慢。
type clientPoller struct {
	n    atomic.Int32
	stop chan struct{}
	once sync.Once
}

func startClientPoll() *clientPoller {
	p := &clientPoller{stop: make(chan struct{})}
	go func() {
		refresh := func() {
			if n, err := tetherClientCount(); err == nil {
				p.n.Store(int32(n))
			}
		}
		refresh()
		t := time.NewTicker(10 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-p.stop:
				return
			case <-t.C:
				refresh()
			}
		}
	}()
	return p
}

func (p *clientPoller) Clients() int { return int(p.n.Load()) }

func (p *clientPoller) Close() { p.once.Do(func() { close(p.stop) }) }

// ---- WinRT 调用 ----

const psPrelude = `
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try { [void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType = WindowsRuntime] } catch {}
try { [void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime] } catch {}
`

func tetherClientCount() (int, error) {
	script := psPrelude + `
try {
    $p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if (-not $p) { Write-Output 0; exit }
    $m = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
    Write-Output $m.ClientCount
} catch { Write-Output 0 }
`
	out, err := execPowerShell(script)
	if err != nil {
		return 0, err
	}
	var n int
	_, _ = fmt.Sscanf(strings.TrimSpace(out), "%d", &n)
	return n, nil
}

func execPowerShell(script string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "powershell",
		"-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script)
	cmd.SysProcAttr = hiddenWindow()
	raw, err := cmd.Output()
	if err != nil {
		if ctx.Err() != nil {
			return "", fmt.Errorf("调用 PowerShell 超时")
		}
		if ee, ok := err.(*exec.ExitError); ok && len(ee.Stderr) > 0 {
			return "", fmt.Errorf("%s", truncate(strings.TrimSpace(string(ee.Stderr)), 300))
		}
		return "", err
	}
	return string(raw), nil
}

// hiddenWindow 让子进程不弹黑框。
func hiddenWindow() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n] + "…"
}
