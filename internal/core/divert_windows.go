//go:build windows

package core

import (
	"fmt"
	"net"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"
)

// WinDivert 的用户态 NAT。
//
// 为什么需要它：热点客户端不读系统代理，它的包里只有 IP 和端口。要在不改
// 客户端设置的前提下接管，就得在 IP 层把连接"掰"到本机。做法是给每个新连接
// 记一条 NAT 记录，把目标改写成 gateway:listenPort，让本机监听器接住；回包
// 再把源地址改回真实服务器——客户端全程无感。
//
// 驱动本身是 WinDivert（MIT），随包放在 <root>/windivert/ 下，由界面负责
// 下载；核心只负责加载。

const (
	windivertLayerNetwork = 0

	// 位域里的 Outbound 位（Layer 8 + Event 8 + Sniffed 1 → 第 17 位）。
	wdFlagOutbound = 1 << 17

	// ERROR_INSUFFICIENT_BUFFER：包比缓冲区大，WinDivert 会丢弃并置此错误码。
	errorInsufficientBuffer = 122
	// ERROR_NO_DATA：非阻塞 WinDivertRecv 没包时的正常返回（不是故障）。
	errorNoData = 232
)

// windivertAddress 对应 WINDIVERT_ADDRESS（x64 下 80 字节）。
//
// 前 16 字节是时间戳与位域，后面是 64 字节的 union；网络层只用到前 12 字节
// （IfIdx / SubIfIdx / Direction）。
type windivertAddress struct {
	Timestamp int64
	Flags     uint32
	Reserved  uint32
	Data      [64]byte
}

func (a *windivertAddress) outbound() bool { return a.Flags&wdFlagOutbound != 0 }

func (a *windivertAddress) ifIdx() uint32 {
	return *(*uint32)(unsafe.Pointer(&a.Data[0]))
}

type divertAPI struct {
	dll   *syscall.LazyDLL
	open  *syscall.LazyProc
	recv  *syscall.LazyProc
	send  *syscall.LazyProc
	close *syscall.LazyProc
}

var (
	divertMu  sync.Mutex
	divertLib *divertAPI
)

// loadDivert 懒加载 WinDivert.dll。失败**不缓存**：用户点「下载驱动」把文件放
// 进来之后，下一次开热点得能直接成功，而不是要重启核心才认。
func loadDivert(baseDir string) (*divertAPI, error) {
	divertMu.Lock()
	defer divertMu.Unlock()
	if divertLib != nil {
		return divertLib, nil
	}
	dir := DivertDir(baseDir)
	dllPath := filepath.Join(dir, "WinDivert.dll")
	if _, err := os.Stat(dllPath); err != nil {
		return nil, fmt.Errorf("缺少 WinDivert 驱动：%s（在热点页面点「下载驱动」）", dllPath)
	}
	if _, err := os.Stat(filepath.Join(dir, "WinDivert64.sys")); err != nil {
		return nil, fmt.Errorf("缺少 WinDivert64.sys，请重新下载驱动到 %s", dir)
	}
	dll := syscall.NewLazyDLL(dllPath)
	if err := dll.Load(); err != nil {
		return nil, fmt.Errorf("加载 WinDivert.dll 失败：%w", err)
	}
	divertLib = &divertAPI{
		dll:   dll,
		open:  dll.NewProc("WinDivertOpen"),
		recv:  dll.NewProc("WinDivertRecv"),
		send:  dll.NewProc("WinDivertSend"),
		close: dll.NewProc("WinDivertClose"),
	}
	return divertLib, nil
}

// divertHandle 是一次过滤会话。
type divertHandle struct {
	api    *divertAPI
	h      uintptr
	once   sync.Once
	closed chan struct{}
}

// divertRedirector 把 NAT 表接到驱动的收发包循环上。
type divertRedirector struct {
	h        *divertHandle
	nat      *natTable
	gateway  net.IP
	port     int
	clients  func() int
	stopOnce sync.Once

	// 计数器只为排障："驱动打开了"不等于"包真的被改写"。
	stats redirectCounters
}

type redirectCounters struct {
	captured    atomic.Int64
	capturedIn  atomic.Int64
	capturedOut atomic.Int64
	syn         atomic.Int64
	rewritten   atomic.Int64
	sendFailed  atomic.Int64
}

// Stats 让状态接口能报告抓包/改写/发送失败数。
func (d *divertRedirector) Stats() redirectStatsSnapshot {
	return redirectStatsSnapshot{
		Captured:   d.stats.captured.Load(),
		CapturedIn: d.stats.capturedIn.Load(),
		CapturedOut: d.stats.capturedOut.Load(),
		SYN:        d.stats.syn.Load(),
		Rewritten:  d.stats.rewritten.Load(),
		SendFailed: d.stats.sendFailed.Load(),
	}
}

func (d *divertRedirector) Close() error {
	d.stopOnce.Do(func() {
		d.h.Close()
	})
	return nil
}

func (d *divertRedirector) Clients() int {
	if d.clients == nil {
		return 0
	}
	return d.clients()
}

func (h *divertHandle) Close() {
	h.once.Do(func() {
		close(h.closed)
		_, _, _ = h.api.close.Call(h.h)
	})
}

// startDivert 在指定网卡上装过滤规则并启动转发循环。
func startDivert(baseDir string, nat *natTable, gateway net.IP, ifIdx uint32, listenPort int, clients func() int) (*divertRedirector, error) {
	api, err := loadDivert(baseDir)
	if err != nil {
		return nil, err
	}
	// 只处理这块网卡上的 IPv4 TCP：inbound 是客户端发来的，outbound 是要改回去的
	// 回包。别的网卡（以太网、VPN）一概不碰。
	filter := fmt.Sprintf("tcp and ip and (inbound or outbound) and ifIdx == %d", ifIdx)
	cfilter, err := syscall.BytePtrFromString(filter)
	if err != nil {
		return nil, err
	}
	handle, _, callErr := api.open.Call(uintptr(unsafe.Pointer(cfilter)), windivertLayerNetwork, 0, 0)
	if handle == 0 || handle == uintptr(^uintptr(0)) {
		return nil, fmt.Errorf("WinDivertOpen 失败：%v（需要管理员权限）", callErr)
	}

	h := &divertHandle{api: api, h: handle, closed: make(chan struct{})}
	red := &divertRedirector{h: h, nat: nat, gateway: gateway, port: listenPort, clients: clients}
	go red.loop()
	return red, nil
}

func (d *divertRedirector) loop() {
	buf := make([]byte, 65535)
	var addr windivertAddress
	for {
		select {
		case <-d.h.closed:
			return
		default:
		}
		// 地址结构每次重置：驱动只填它关心的字段，残留的旧方向位会让包被
		// 当成反方向处理。
		addr = windivertAddress{}
		n, err := d.recv(buf, &addr)
		if err != nil || n <= 0 {
			if err == syscall.Errno(errorInsufficientBuffer) {
				continue // 超大包，直接丢；TCP 不会走到这里
			}
			if err == syscall.Errno(errorNoData) {
				// 没包时立刻返回（非阻塞）。空转 2ms 免得烧满 CPU。
				time.Sleep(2 * time.Millisecond)
				continue
			}
			select {
			case <-d.h.closed:
				return
			default:
			}
			// 持续失败时别空转把 CPU 烧满（句柄失效、驱动被卸载等）。
			time.Sleep(2 * time.Millisecond)
			continue
		}
		d.stats.captured.Add(1)
		if addr.outbound() {
			d.stats.capturedOut.Add(1)
		} else {
			d.stats.capturedIn.Add(1)
		}
		// 包长以 IP 头里的 totalLen 为准，parseIPv4TCP 会按它截取 p.buf。
		p, perr := parseIPv4TCP(buf[:n])
		if perr != nil {
			// filter 已限定 tcp+ip，走到这里的是分片或畸形包，丢弃。
			continue
		}
		if addr.outbound() {
			d.rewriteOutbound(p)
		} else {
			if p.IsSYN() {
				d.stats.syn.Add(1)
			}
			d.rewriteInbound(p)
		}
		if e := d.send(p.buf, &addr); e != nil {
			d.stats.sendFailed.Add(1)
		}
	}
}

// rewriteInbound：客户端 → 服务器。新连接记表并改目标，之后按表保持改写。
func (d *divertRedirector) rewriteInbound(p *ipv4TCP) {
	if p.IsSYN() {
		d.nat.put(p.SrcIP(), p.SrcPort(), p.DstIP(), p.DstPort())
		p.SetDst(d.gateway, uint16(d.port))
		d.stats.rewritten.Add(1)
		return
	}
	// 已经指向本机的包不用再改（重复注入时会发生）。
	if p.DstIP().Equal(d.gateway) && int(p.DstPort()) == d.port {
		return
	}
	if e := d.nat.lookupByClient(p.SrcIP(), p.SrcPort()); e != nil {
		p.SetDst(d.gateway, uint16(d.port))
		d.stats.rewritten.Add(1)
	}
}

// rewriteOutbound：本机 → 客户端。把源地址换回原始目标，客户端才认这个回包。
func (d *divertRedirector) rewriteOutbound(p *ipv4TCP) {
	if !p.SrcIP().Equal(d.gateway) || int(p.SrcPort()) != d.port {
		return
	}
	if e := d.nat.lookupByClientDest(p.DstIP(), p.DstPort()); e != nil {
		p.SetSrc(e.targetIP, e.targetPort)
		d.stats.rewritten.Add(1)
	}
}

// WinDivert 2.x 的 Recv / Send 都是 5 个参数，第 4 个是长度出参（UINT*），
// 第 5 个才是地址结构：
//
//	BOOL WinDivertRecv(HANDLE, VOID *pPacket, UINT packetLen, UINT *pRecvLen, WINDIVERT_ADDRESS *pAddr);
//	BOOL WinDivertSend(HANDLE, const VOID *pPacket, UINT packetLen, UINT *pSendLen, const WINDIVERT_ADDRESS *pAddr);
//
// 少传一个参数，驱动就会把地址写进 r9 里那个野指针，进程当场崩。1.1.x 才是
// 4 参数的老签名，别混用。
func (d *divertRedirector) recv(buf []byte, addr *windivertAddress) (int, error) {
	var n uint32
	r, _, err := d.h.api.recv.Call(
		d.h.h,
		uintptr(unsafe.Pointer(&buf[0])),
		uintptr(len(buf)),
		uintptr(unsafe.Pointer(&n)),
		uintptr(unsafe.Pointer(addr)),
	)
	if r == 0 {
		return 0, err
	}
	return int(n), nil
}

func (d *divertRedirector) send(pkt []byte, addr *windivertAddress) error {
	var n uint32
	r, _, err := d.h.api.send.Call(
		d.h.h,
		uintptr(unsafe.Pointer(&pkt[0])),
		uintptr(len(pkt)),
		uintptr(unsafe.Pointer(&n)),
		uintptr(unsafe.Pointer(addr)),
	)
	if r == 0 {
		return err
	}
	return nil
}
