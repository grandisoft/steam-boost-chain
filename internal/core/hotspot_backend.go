package core

import "net"

// hotspotBackend 是平台相关的那一半：开热点、拿到网关地址、把热点网段的
// TCP 流量重定向到本程序。跨平台的调度逻辑在 hotspot.go 里。
type hotspotBackend interface {
	// Prepare 检查平台能力并选定无线网卡。失败时返回的错误会直接显示给用户。
	Prepare(adapter string) (hotspotNetInfo, error)
	// Enable 打开热点（SSID / 密码）。
	Enable(ssid, password string) error
	// Disable 关闭热点并恢复网卡。
	Disable() error
	// Gateway 返回热点网关地址（客户端看到的默认网关，也就是本机在热点网段上的 IP）。
	Gateway() (net.IP, error)
	// StartRedirect 把网关上收到的 TCP 连接导向 listenPort。
	StartRedirect(nat *natTable, gateway net.IP, listenPort int) (redirector, error)
}

type hotspotNetInfo struct {
	Adapter string // 网卡描述
	Desc    string // 给界面看的补充信息（驱动名、能力等）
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
