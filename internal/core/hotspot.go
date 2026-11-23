package core

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// 链式热点：用无线网卡开一个 Wi-Fi 热点，把热点客户端的流量接到本程序。
//
// 客户端不读系统代理设置，所以必须在 IP 层把连接"抢"过来。这一步由平台后端
// 完成（Windows 用 WinDivert 做用户态 NAT）：它把每个新连接的目标改写成
// gateway:listenPort，并在这里把原始目标记进 NAT 表。于是本文件只需要关心
// ——这条连接原本要去哪、该走代理还是直连——然后把两个方向对接起来。

const (
	// HotspotListenPort 是热点流量被改写后的落点（在热点网关地址上监听）。
	// 用固定端口而不是端口池：客户端靠 (源 IP, 源端口) 就能唯一区分连接，
	// 省掉一套端口分配与回收。
	HotspotListenPort = 18899

	// sniffLimit 是嗅探首包最多读多少字节。TLS ClientHello 通常在 1KB 以内，
	// 给 4KB 足以覆盖 SNI 在扩展链末尾的情况。
	sniffLimit = 4096

	HotspotModeGlobal = "global" // 全部走上游
	HotspotModeSplit  = "split"  // 走规则引擎

	natIdleTimeout = 5 * time.Minute
)

// HotspotSettings 存在插件文件的 settings 里，由界面读写。
type HotspotSettings struct {
	Mode      string `json:"mode"`              // global | split
	SSID      string `json:"ssid"`              // 热点名
	Password  string `json:"password"`          // 至少 8 位，WPA2 要求
	Adapter   string `json:"adapter,omitempty"` // 无线网卡描述，空 = 自动挑一个
	AutoStart bool   `json:"autoStart"`         // 核心启动时自动开
}

// Normalize 补齐默认值并纠正非法组合，保证从插件文件读到的设置总能用。
func (s HotspotSettings) Normalize() HotspotSettings {
	if s.Mode != HotspotModeGlobal && s.Mode != HotspotModeSplit {
		s.Mode = HotspotModeSplit
	}
	if strings.TrimSpace(s.SSID) == "" {
		s.SSID = "ChainHotspot"
	}
	if len(s.Password) < 8 {
		s.Password = "chainhotspot"
	}
	return s
}

// HotspotState 是给界面看的运行状态。
type HotspotState struct {
	Running     bool   `json:"running"`
	Mode        string `json:"mode"`
	SSID        string `json:"ssid"`
	Adapter     string `json:"adapter"`
	Gateway     string `json:"gateway"`
	Clients     int    `json:"clients"`
	Connections int64  `json:"connections"`
	BytesUp     int64  `json:"bytesUp"`
	BytesDown   int64  `json:"bytesDown"`
	// Busy / Phase 表示正在开关热点的中间态（starting / stopping）。WinRT 起
	// 热点要好几秒，接口改成后台执行，界面靠轮询看进度。
	Busy  bool   `json:"busy"`
	Phase string `json:"phase"`
	// Error 是最近一次失败原因；空表示正常。
	Error string `json:"error"`
	// Note 是给用户看的补充说明（例如"驱动未安装，已退化为仅监听"）。
	Note string `json:"note"`
	// Supported 表示当前平台/网卡能不能开热点。
	Supported bool `json:"supported"`
}

// Hotspot 是热点的运行时。同一时刻只允许一个实例在跑。
type Hotspot struct {
	proxy   *Proxy
	backend hotspotBackend

	mu       sync.RWMutex
	settings HotspotSettings
	state    HotspotState
	busy     bool // 正在开或关，避免重复点按钮叠出两个热点

	ln       net.Listener
	nat      *natTable
	redirect redirector
	cancel   context.CancelFunc
	wg       sync.WaitGroup

	conns atomic.Int64
	up    atomic.Int64
	down  atomic.Int64
}

func NewHotspot(p *Proxy) *Hotspot {
	return &Hotspot{proxy: p, backend: newHotspotBackend(p.cfg.BaseDir), nat: newNATTable()}
}

// Settings 返回当前配置（已规范化）。
func (h *Hotspot) Settings() HotspotSettings {
	h.mu.RLock()
	defer h.mu.RUnlock()
	return h.settings
}

// Configure 更新设置。运行中只允许改模式（改 SSID/密码要重启热点）。
func (h *Hotspot) Configure(s HotspotSettings) HotspotSettings {
	s = s.Normalize()
	h.mu.Lock()
	h.settings = s
	h.state.Mode = s.Mode
	h.mu.Unlock()
	return s
}

// State 汇总一次快照。客户端数是问后端要的，可能为 0（后端不支持统计）。
func (h *Hotspot) State() HotspotState {
	h.mu.RLock()
	st := h.state
	red := h.redirect
	h.mu.RUnlock()
	st.Connections = h.conns.Load()
	st.BytesUp = h.up.Load()
	st.BytesDown = h.down.Load()
	if st.Running && red != nil {
		st.Clients = redirectClients(red)
	}
	return st
}

// Start 打开热点并开始接管流量。
func (h *Hotspot) Start() error {
	h.mu.Lock()
	if h.state.Running {
		h.mu.Unlock()
		return nil
	}
	s := h.settings
	h.state.Error = ""
	h.state.Note = ""
	h.mu.Unlock()

	be := h.backend
	info, err := be.Prepare(s.Adapter)
	if err != nil {
		h.fail(err)
		return err
	}

	if err := be.Enable(s.SSID, s.Password); err != nil {
		h.fail(err)
		return err
	}
	gateway, err := be.Gateway()
	if err != nil {
		_ = be.Disable()
		h.fail(err)
		return err
	}

	addr := net.JoinHostPort(gateway.String(), fmt.Sprint(HotspotListenPort))
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		_ = be.Disable()
		h.fail(fmt.Errorf("监听 %s 失败：%w（端口可能被占用）", addr, err))
		return err
	}

	ctx, cancel := context.WithCancel(context.Background())
	h.mu.Lock()
	h.settings = s
	h.ln = ln
	h.cancel = cancel
	h.state = HotspotState{
		Running:   true,
		Mode:      s.Mode,
		SSID:      s.SSID,
		Adapter:   info.Adapter,
		Gateway:   gateway.String(),
		Supported: true,
	}
	h.mu.Unlock()

	h.wg.Add(1)
	go h.serve(ctx, ln)
	h.wg.Add(1)
	go h.reapNAT(ctx)

	red, rerr := be.StartRedirect(h.nat, gateway, HotspotListenPort)
	if rerr != nil {
		// 热点已经开起来了，但流量没接管：如实告诉用户，别让他以为设备能上网。
		h.mu.Lock()
		h.state.Note = "热点已开启，但流量接管失败：" + rerr.Error() +
			"（装好驱动后关闭再开启一次热点即可）"
		h.mu.Unlock()
	} else {
		h.mu.Lock()
		h.redirect = red
		h.mu.Unlock()
	}
	return nil
}

// Stop 关闭热点、停止接管并恢复网卡状态。
func (h *Hotspot) Stop() error {
	h.mu.Lock()
	wasRunning := h.state.Running
	red := h.redirect
	cancel := h.cancel
	ln := h.ln
	h.redirect = nil
	h.cancel = nil
	h.ln = nil
	h.state.Running = false
	h.state.Clients = 0
	h.mu.Unlock()

	if cancel != nil {
		cancel()
	}
	if red != nil {
		_ = red.Close()
	}
	if ln != nil {
		_ = ln.Close()
	}
	h.wg.Wait()
	h.nat.reset()
	if wasRunning {
		return h.backend.Disable()
	}
	return nil
}

// StartAsync 在后台开热点。WinRT 起热点 + 装防火墙规则 + 开驱动要好几秒，
// 同步做会让界面的 HTTP 请求先超时，用户看到"失败"但其实正在开。
func (h *Hotspot) StartAsync() bool {
	h.mu.Lock()
	if h.busy || h.state.Running {
		h.mu.Unlock()
		return false
	}
	h.busy = true
	h.state.Busy, h.state.Phase = true, "starting"
	h.state.Error = ""
	h.state.Note = ""
	h.mu.Unlock()

	go func() {
		err := h.Start()
		h.mu.Lock()
		h.busy = false
		h.state.Busy, h.state.Phase = false, ""
		if err != nil && h.state.Error == "" {
			h.state.Error = err.Error()
		}
		h.mu.Unlock()
	}()
	return true
}

// StopAsync 在后台关热点：关 WinRT 热点同样要起一次 PowerShell。
func (h *Hotspot) StopAsync() bool {
	h.mu.Lock()
	if h.busy || !h.state.Running {
		h.mu.Unlock()
		return false
	}
	h.busy = true
	h.state.Busy, h.state.Phase = true, "stopping"
	h.mu.Unlock()

	go func() {
		_ = h.Stop()
		h.mu.Lock()
		h.busy = false
		h.state.Busy, h.state.Phase = false, ""
		h.mu.Unlock()
	}()
	return true
}

// isPrivateAddress 判断目标是不是内网/本机地址。热点上的设备访问局域网里的
// 设备时不该经过上游代理。
func isPrivateAddress(ip net.IP) bool {
	if ip == nil {
		return false
	}
	v4 := ip.To4()
	if v4 == nil {
		return ip.IsLoopback() || ip.IsLinkLocalUnicast()
	}
	return v4.IsPrivate() || v4.IsLoopback() || v4.IsLinkLocalUnicast() || v4.IsUnspecified()
}

func (h *Hotspot) fail(err error) {
	h.mu.Lock()
	h.state.Running = false
	h.state.Error = err.Error()
	h.mu.Unlock()
}

func (h *Hotspot) serve(ctx context.Context, ln net.Listener) {
	defer h.wg.Done()
	for {
		conn, err := ln.Accept()
		if err != nil {
			select {
			case <-ctx.Done():
				return
			default:
			}
			if errors.Is(err, net.ErrClosed) {
				return
			}
			continue
		}
		h.wg.Add(1)
		go func() {
			defer h.wg.Done()
			h.handle(ctx, conn)
		}()
	}
}

// handle 处理一条被劫持的连接：认目标 → 决策 → 拨号 → 双向搬运。
func (h *Hotspot) handle(ctx context.Context, conn net.Conn) {
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(15 * time.Second))

	clientAddr, _ := conn.RemoteAddr().(*net.TCPAddr)
	if clientAddr == nil {
		return
	}
	entry := h.nat.lookupByClient(clientAddr.IP, uint16(clientAddr.Port))
	if entry == nil {
		// 没有 NAT 记录：可能是用户手动连了网关上的端口，直接拒绝。
		return
	}
	targetIP, targetPort := entry.targetIP, entry.targetPort

	br := bufio.NewReaderSize(conn, sniffLimit)
	head, _ := br.Peek(sniffLimit)
	sniffed := Sniff(head)

	host := sniffed.Host
	if host == "" {
		host = targetIP.String() // 认不出域名就按 IP 决策：规则都是域名，会落到默认动作
	}

	s := h.Settings()
	action, rule := "proxy", "hotspot:global"
	if s.Mode != HotspotModeGlobal {
		d := h.proxy.cfg.Decide(host, int(targetPort), "")
		action, rule = d.Action, d.Rule
	} else if isPrivateAddress(targetIP) {
		// 全局模式也不该把内网流量丢给上游：热点设备访问局域网里的 NAS、
		// 打印机、路由器管理页时，上游代理根本够不着这些地址。
		action, rule = "direct", "private-ip"
	}
	if action == "proxy" && h.proxy.cfg.UpstreamURL() == "" {
		action, rule = "direct", "no-upstream"
	}

	addr := net.JoinHostPort(targetIP.String(), fmt.Sprint(targetPort))
	started := time.Now()
	var upstream net.Conn
	var err error
	if action == "block" {
		h.record(host, targetPort, action, rule, "403", started, 0, 0)
		return
	}
	if action == "proxy" {
		h.proxy.mu.RLock()
		d := h.proxy.dialer
		h.proxy.mu.RUnlock()
		upstream, err = d.Dial(ctx, "tcp", addr, true)
	} else {
		upstream, err = raceDial(ctx, "tcp", addr)
	}
	if err != nil {
		h.record(host, targetPort, action, rule, "502", started, 0, 0)
		return
	}
	defer upstream.Close()
	_ = conn.SetDeadline(time.Time{})
	_ = upstream.SetDeadline(time.Time{})

	h.conns.Add(1)
	var nUp, nDown int64
	done := make(chan struct{}, 2)
	go func() {
		n, _ := io.Copy(&countWriter{w: upstream, n: &nUp}, br)
		if tcp, ok := upstream.(*net.TCPConn); ok && n > 0 {
			_ = tcp.CloseWrite()
		}
		done <- struct{}{}
	}()
	go func() {
		_, _ = io.Copy(&countWriter{w: conn, n: &nDown}, upstream)
		if tcp, ok := conn.(*net.TCPConn); ok {
			_ = tcp.CloseWrite()
		}
		done <- struct{}{}
	}()
	<-done
	<-done
	h.up.Add(nUp)
	h.down.Add(nDown)
	h.record(host, targetPort, action, rule, "200", started, nUp, nDown)
}

// record 把热点流量也写进流量监视，界面上能和 Steam 的请求排在一起看。
func (h *Hotspot) record(host string, port uint16, action, rule, status string, started time.Time, up, down int64) {
	h.proxy.store.Add(Record{
		Time:      started.Format("15:04:05.000"),
		Action:    action,
		Rule:      rule,
		Host:      host,
		Port:      int(port),
		Method:    "HOTSPOT",
		Scheme:    "tcp",
		Mode:      "hotspot",
		Status:    status,
		BytesUp:   up,
		BytesDown: down,
		Duration:  time.Since(started).Milliseconds(),
	})
}

func (h *Hotspot) reapNAT(ctx context.Context) {
	defer h.wg.Done()
	t := time.NewTicker(30 * time.Second)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			h.nat.reap(natIdleTimeout)
		}
	}
}

// ---- NAT 表 ----

type natKey struct {
	ip   string
	port uint16
}

type natEntry struct {
	clientIP   net.IP
	clientPort uint16
	targetIP   net.IP
	targetPort uint16
	last       time.Time
}

type natTable struct {
	mu     sync.Mutex
	byConn map[natKey]*natEntry
}

func newNATTable() *natTable { return &natTable{byConn: make(map[natKey]*natEntry)} }

func (t *natTable) put(clientIP net.IP, clientPort uint16, targetIP net.IP, targetPort uint16) {
	t.mu.Lock()
	defer t.mu.Unlock()
	k := natKey{ip: clientIP.String(), port: clientPort}
	t.byConn[k] = &natEntry{
		clientIP: clientIP, clientPort: clientPort,
		targetIP: targetIP, targetPort: targetPort,
		last: time.Now(),
	}
}

func (t *natTable) lookupByClient(clientIP net.IP, clientPort uint16) *natEntry {
	t.mu.Lock()
	defer t.mu.Unlock()
	e := t.byConn[natKey{ip: clientIP.String(), port: clientPort}]
	if e != nil {
		e.last = time.Now()
	}
	return e
}

// 出站回包只有 (源=网关, 目的=客户端)，目标端口就是客户端的源端口。
func (t *natTable) lookupByClientDest(clientIP net.IP, clientPort uint16) *natEntry {
	return t.lookupByClient(clientIP, clientPort)
}

func (t *natTable) reap(idle time.Duration) {
	cutoff := time.Now().Add(-idle)
	t.mu.Lock()
	defer t.mu.Unlock()
	for k, e := range t.byConn {
		if e.last.Before(cutoff) {
			delete(t.byConn, k)
		}
	}
}

func (t *natTable) reset() {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.byConn = make(map[natKey]*natEntry)
}

func (t *natTable) size() int {
	t.mu.Lock()
	defer t.mu.Unlock()
	return len(t.byConn)
}

// ---- 控制 API ----

// HotspotPluginID 是内置热点插件的 id，配置存在它的 settings 里。
const HotspotPluginID = "chain-hotspot"

// DivertDir 是 WinDivert 的存放目录（界面按同一路径下载）。
func DivertDir(baseDir string) string { return filepath.Join(baseDir, "windivert") }

// divertReady 判断驱动文件是否齐全。缺文件时界面提示先下载，而不是等用户
// 点了「开启」再看一句 WinDivertOpen 失败。
func divertReady(baseDir string) bool {
	dir := DivertDir(baseDir)
	for _, name := range []string{"WinDivert.dll", "WinDivert64.sys"} {
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			return false
		}
	}
	return true
}

type hotspotRequest struct {
	Action    *string `json:"action"` // start | stop
	Mode      *string `json:"mode"`
	Adapter   *string `json:"adapter"`
	AutoStart *bool   `json:"autoStart"`
}

// HandleHotspot 是控制接口的 /api/hotspot：GET 取状态，POST 改设置或启停。
func (h *Hotspot) HandleHotspot(w http.ResponseWriter, r *http.Request) {
	switch r.Method {
	case http.MethodGet:
		h.writeState(w)
	case http.MethodPost, http.MethodPut:
		var req hotspotRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
			return
		}
		s := h.Settings()
		if req.Mode != nil {
			s.Mode = *req.Mode
		}
		if req.Adapter != nil {
			s.Adapter = *req.Adapter
		}
		if req.AutoStart != nil {
			s.AutoStart = *req.AutoStart
		}
		h.Configure(s)

		if req.Action != nil {
			switch *req.Action {
			case "start":
				h.StartAsync()
			case "stop":
				h.StopAsync()
			default:
				writeJSON(w, map[string]interface{}{"ok": false, "error": "action 只能是 start 或 stop"})
				return
			}
		}
		h.writeState(w)
	default:
		http.Error(w, "GET or POST required", http.StatusMethodNotAllowed)
	}
}

func (h *Hotspot) writeState(w http.ResponseWriter) {
	st := h.State()
	writeJSON(w, map[string]interface{}{
		"ok":       st.Error == "",
		"state":    st,
		"settings": h.Settings(),
		"divert": map[string]interface{}{
			"present": divertReady(h.proxy.cfg.BaseDir),
			"dir":     DivertDir(h.proxy.cfg.BaseDir),
		},
		"platform": runtime.GOOS,
	})
}

// settingsFromPlugin 从插件文件里读出热点配置；没这个文件就返回 false。
func (h *Hotspot) settingsFromPlugin() (HotspotSettings, bool) {
	games, err := LoadPlugins(h.proxy.cfg.BaseDir)
	if err != nil {
		return HotspotSettings{}, false
	}
	for _, g := range games {
		if g.ID != HotspotPluginID {
			continue
		}
		var s HotspotSettings
		if len(g.Settings) > 0 {
			_ = json.Unmarshal(g.Settings, &s)
		}
		return s.Normalize(), true
	}
	return HotspotSettings{}, false
}

// AutoStartHotspot 是给 main 用的入口：失败只记录，不影响核心启动。
func (p *Proxy) AutoStartHotspot() error { return p.hotspot.AutoStart() }

// AutoStart 在核心启动时按插件配置决定要不要直接把热点开起来。
func (h *Hotspot) AutoStart() error {
	s, ok := h.settingsFromPlugin()
	if !ok {
		return nil
	}
	h.Configure(s)
	if !s.AutoStart {
		return nil
	}
	return h.Start()
}
