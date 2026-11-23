//go:build windows

package core

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Windows 的移动热点没有"设置 SSID/密码"的公开 API：WinRT 的
// NetworkOperatorTetheringManager 只能开/关，名称与密码沿用系统「移动热点」
// 页里的设置。所以插件负责开热点并接管流量，热点名让用户在系统设置里改
// （页面给了跳转按钮），比去改注册表里那段二进制 XML 稳妥得多。

type windowsBackend struct {
	baseDir string
	adapter string
	gateway net.IP
	ifIdx   uint32

	stopClients chan struct{}
	clients     atomic.Int32
	clientOnce  sync.Once
}

func newHotspotBackend(baseDir string) hotspotBackend {
	return &windowsBackend{baseDir: baseDir}
}

// Prepare 选网卡。热点能不能开最终由 Enable 决定——Win10 之后没有可靠的
// "这块网卡支持不支持"查询接口，与其猜，不如真开一次并把失败原因带回去。
func (b *windowsBackend) Prepare(adapter string) (hotspotNetInfo, error) {
	name, desc, err := pickWirelessAdapter(adapter)
	if err != nil {
		return hotspotNetInfo{}, err
	}
	b.adapter = name
	return hotspotNetInfo{
		Adapter: name,
		Desc:    strings.TrimSpace(desc + " · 热点名沿用系统「移动热点」设置"),
	}, nil
}

func (b *windowsBackend) Enable(string, string) error {
	res := tether(true)
	if !res.OK {
		return fmt.Errorf("开启移动热点失败：%s", res.describe())
	}
	return nil
}

func (b *windowsBackend) Disable() error {
	if b.stopClients != nil {
		close(b.stopClients)
		b.stopClients = nil
	}
	res := tether(false)
	if !res.OK && res.Reason != "not-running" {
		return fmt.Errorf("关闭移动热点失败：%s", res.describe())
	}
	return nil
}

// Gateway 找热点网关。Windows ICS 固定给热点网段 192.168.137.0/24，
// 本机就是 .1；这里按实际网卡地址取，避免假设失败。
func (b *windowsBackend) Gateway() (net.IP, error) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return nil, err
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
				b.gateway = ip
				b.ifIdx = uint32(ifc.Index)
				return ip, nil
			}
		}
	}
	return nil, fmt.Errorf("没找到热点网关（192.168.137.x）：热点可能没真正启动")
}

func (b *windowsBackend) StartRedirect(nat *natTable, gateway net.IP, listenPort int) (redirector, error) {
	if b.ifIdx == 0 {
		return nil, fmt.Errorf("热点网卡索引未知")
	}
	// 改写后的连接是"从热点网段连本机端口"，走的是入站规则。不放行的话
	// 客户端 SYN 会被防火墙静默丢掉，表现就是"连上了热点但打不开网页"。
	// 失败不阻塞启动：可能已经有规则，也可能用户自己管防火墙。
	_ = ensureFirewallRule(listenPort)
	b.stopClients = make(chan struct{})
	b.pollClients(b.stopClients)
	return startDivert(b.baseDir, nat, gateway, b.ifIdx, listenPort, func() int {
		return int(b.clients.Load())
	})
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

// pollClients 每 10 秒问一次已连接设备数；页面刷状态时不至于每次都起进程。
func (b *windowsBackend) pollClients(stop chan struct{}) {
	refresh := func() {
		if n, err := tetherClientCount(); err == nil {
			b.clients.Store(int32(n))
		}
	}
	go func() {
		refresh()
		t := time.NewTicker(10 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-stop:
				return
			case <-t.C:
				refresh()
			}
		}
	}()
}

// ---- WinRT 调用 ----

type tetherResult struct {
	OK      bool   `json:"ok"`
	Reason  string `json:"reason"`
	Status  string `json:"status"`
	Message string `json:"message"`
}

func (r tetherResult) describe() string {
	if r.Message != "" {
		return r.Message
	}
	if r.Status != "" {
		return r.Status
	}
	return "未知原因"
}

const psPrelude = `
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try { [void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType = WindowsRuntime] } catch {}
try { [void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime] } catch {}
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation` + "`" + `1'
})[0]
function Await($op, $type) {
    $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    $t.Result
}
function Get-Manager {
    $p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if (-not $p) { throw 'no-internet-profile' }
    [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
}
`

func tether(start bool) tetherResult {
	action := "StopTetheringAsync"
	if start {
		action = "StartTetheringAsync"
	}
	script := psPrelude + `
try {
    $m = Get-Manager
    $r = Await ($m.` + action + `()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
    $s = "$($r.Status)"
    @{ ok = ($s -eq 'Success'); status = $s; reason = $s } | ConvertTo-Json -Compress
} catch {
    $msg = "$($_.Exception.Message)"
    $reason = 'error'
    if ($msg -like '*no-internet-profile*') { $reason = 'no-internet-profile' }
    if ($msg -like '*not running*' -or $msg -like '*not started*') { $reason = 'not-running' }
    @{ ok = $false; status = ''; reason = $reason; message = $msg } | ConvertTo-Json -Compress
}
`
	var res tetherResult
	if err := runPowerShell(script, &res); err != nil {
		return tetherResult{Message: err.Error()}
	}
	if res.Message == "no-internet-profile" {
		res.Message = "本机没有可用的 Internet 连接，热点无法共享网络"
	}
	return res
}

func tetherClientCount() (int, error) {
	script := psPrelude + `
try { $m = Get-Manager; Write-Output $m.ClientCount } catch { Write-Output 0 }
`
	out, err := execPowerShell(script)
	if err != nil {
		return 0, err
	}
	var n int
	_, _ = fmt.Sscanf(strings.TrimSpace(out), "%d", &n)
	return n, nil
}

// pickWirelessAdapter 取第一块无线网卡；adapter 非空时按描述精确匹配。
func pickWirelessAdapter(want string) (string, string, error) {
	script := `
try {
  $list = Get-NetAdapter -Physical -ErrorAction Stop | Where-Object { $_.PhysicalMediaType -like '*802.11*' }
  if (-not $list) { @{ ok = $false; message = '没有找到无线网卡' } | ConvertTo-Json -Compress; exit }
  $items = @($list | ForEach-Object { @{ name = $_.Name; desc = $_.InterfaceDescription; status = "$($_.Status)" } })
  @{ ok = $true; items = $items } | ConvertTo-Json -Compress -Depth 4
} catch {
  @{ ok = $false; message = "$($_.Exception.Message)" } | ConvertTo-Json -Compress
}
`
	var res struct {
		OK      bool   `json:"ok"`
		Message string `json:"message"`
		Items   []struct {
			Name   string `json:"name"`
			Desc   string `json:"desc"`
			Status string `json:"status"`
		} `json:"items"`
	}
	if err := runPowerShell(script, &res); err != nil {
		return "", "", err
	}
	if !res.OK || len(res.Items) == 0 {
		if res.Message == "" {
			res.Message = "没有找到无线网卡"
		}
		return "", "", fmt.Errorf("%s；链式热点需要一块可用的 Wi-Fi 网卡", res.Message)
	}
	if want != "" {
		for _, it := range res.Items {
			if strings.EqualFold(it.Name, want) || strings.EqualFold(it.Desc, want) {
				return it.Name, it.Desc, nil
			}
		}
		return "", "", fmt.Errorf("插件的网卡设置「%s」没有匹配到无线网卡", want)
	}
	return res.Items[0].Name, res.Items[0].Desc, nil
}

func runPowerShell(script string, out interface{}) error {
	raw, err := execPowerShell(script)
	if err != nil {
		return err
	}
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return fmt.Errorf("PowerShell 没有返回内容")
	}
	if err := json.Unmarshal([]byte(raw), out); err != nil {
		return fmt.Errorf("解析 PowerShell 输出失败：%w（原始输出：%s）", err, truncate(raw, 200))
	}
	return nil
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
