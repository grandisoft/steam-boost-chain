package core

import "net"

// hotspotBackend 是平台相关的那一半：找到系统热点、把热点网段的 TCP 流量
// 重定向到本程序。跨平台的调度逻辑在 hotspot.go 里。
//
// 开热点不在这里：SSID、密码、开关都归系统「移动热点」，本程序只当上游。
// 这样关掉程序不会把用户的设备踢下线，也省掉一堆和 WinRT/DHCP 搏斗的代码。
type hotspotBackend interface {
	// SystemActive 报告系统热点是否已开启；开着就顺手把网关和网卡名带出来。
	// 这是纯本地查询，界面每 4 秒轮询一次会调它，必须够快。
	SystemActive() (hotspotNetInfo, bool)
	// Attach 在热点网卡上装过滤规则，把流量导向 listenPort。
	Attach(nat *natTable, info hotspotNetInfo, listenPort int) (redirector, error)
	// Supported 表示当前平台有没有实现上面两件事。
	Supported() bool
}

type hotspotNetInfo struct {
	Adapter string // 网卡名
	Gateway net.IP // 本机在热点网段上的地址，客户端看到的默认网关
}

// redirector 是"流量接管"句柄，Close 时卸载过滤规则。
type redirector interface {
	Close() error
}

// redirectClients 让后端可选地报告已连接设备数。
func redirectClients(r redirector) int {
	if c, ok := r.(interface{ Clients() int }); ok {
		return c.Clients()
	}
	return 0
}

// redirectStatsSnapshot 是接管链路的排障计数器。
// "接管中"只是驱动打开成功；真正有没有拦到包、有没有改写，全看这里。
type redirectStatsSnapshot struct {
	Captured   int64 `json:"captured"`   // Recv 成功返回的包数
	CapturedIn int64 `json:"capturedIn"` // 其中入站
	CapturedOut int64 `json:"capturedOut"` // 其中出站
	SYN        int64 `json:"syn"`        // 看到的入站 SYN 数
	Rewritten  int64 `json:"rewritten"`  // 实际改写过的包数
	SendFailed int64 `json:"sendFailed"` // 重新注入失败数
}

func redirectStats(r redirector) redirectStatsSnapshot {
	if s, ok := r.(interface{ Stats() redirectStatsSnapshot }); ok {
		return s.Stats()
	}
	return redirectStatsSnapshot{}
}
