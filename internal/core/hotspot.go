package core

import (
	"bytes"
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
	"sync"
	"sync/atomic"
	"time"
)

// 链式热点：给 Windows「移动热点」当上游，把热点客户端的流量接到本程序。
//
// 热点本身不归本程序管——SSID、密码、开关都在系统「设置 → 移动热点」里，
// 关掉程序也不影响热点继续工作。本程序只做一件事：发现系统热点已经开起来
// （网关网段 192.168.137.0/24），把这块网卡上的新连接接到自己身上。
//
// 客户端不读系统代理，所以必须在 IP 层把连接"抢"过来。这一步由平台后端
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

	// systemPollInterval 是"系统热点还在不在"的检查间隔。查网卡是纯 Go 的
	// 内存操作，几乎不花钱，所以可以查得勤一点：用户在系统设置里关掉热点后，
	// 接管能在 5 秒内自己收摊，而不是留着一个连不上任何设备的监听器。
	systemPollInterval = 5 * time.Second
)

// errSystemHotspotOff 是"热点根本没开"时的提示。这是最常见的失败原因，
// 文案要直接告诉用户去哪开，而不是丢一句网关没找到。
var errSystemHotspotOff = errors.New(
	"系统「移动热点」没有开启：请先到 设置 → 网络和 Internet → 移动热点 打开它，" +
		"再回到这里点「开始接管」")

// HotspotSettings 存在插件文件的 settings 里，由界面读写。
//
// 没有 SSID / 密码：那是系统热点的配置，Windows 没给第三方程序改的口子，
// 与其让用户在插件里填一份改了不生效的值，不如把入口指向系统设置。
type HotspotSettings struct {
	Mode      string `json:"mode"`      // global | split
	AutoStart bool   `json:"autoStart"` // 核心启动时若系统热点已开，自动接管
}

// Normalize 补齐默认值并纠正非法组合，保证从插件文件读到的设置总能用。
func (s HotspotSettings) Normalize() HotspotSettings {
	if s.Mode != HotspotModeGlobal && s.Mode != HotspotModeSplit {
		s.Mode = HotspotModeSplit
	}
	return s
}

// HotspotState 是给界面看的运行状态。
type HotspotState struct {
	// Running 表示"正在接管"：系统热点开着，且本程序已经接住了它的流量。
	Running bool   `json:"running"`
	Mode    string `json:"mode"`
	Adapter string `json:"adapter"`
	Gateway string `json:"gateway"`
	Clients int    `json:"clients"`
	// SystemHotspot 表示系统「移动热点」自己是不是开着。热点归系统管，
	// 界面的主按钮要按这个值决定是"去开启热点"还是"开始接管"。
	SystemHotspot bool  `json:"systemHotspot"`
	Connections   int64 `json:"connections"`
	BytesUp       int64 `json:"bytesUp"`
	BytesDown     int64 `json:"bytesDown"`
	// 接管链路计数器：running 只代表驱动打开，这些才说明包有没有真的被改写。
	Stats redirectStatsSnapshot `json:"stats"`
	// Busy / Phase 表示正在接管或撤销接管的中间态（attaching / detaching）。
	// 装防火墙规则 + 开驱动要几秒，接口改成后台执行，界面靠轮询看进度。
	Busy  bool   `json:"busy"`
	Phase string `json:"phase"`
	// Error 是最近一次失败原因；空表示正常。
	Error string `json:"error"`
	// Note 是给用户看的补充说明（例如"驱动没装，已退化为仅监听"）。
	Note string `json:"note"`
	// Supported 表示当前平台能不能做接管。
	Supported bool `json:"supported"`
}

// Hotspot 是热点的运行时。同一时刻只允许一个实例在跑。
type Hotspot struct {
	proxy   *Proxy
	backend hotspotBackend

	mu       sync.RWMutex
	settings HotspotSettings
	state    HotspotState
	busy     bool // 正在接管或撤销，避免重复点按钮叠出两套监听

	ln       net.Listener
	nat      *natTable
	redirect redirector
	cancel   context.CancelFunc
	wg       sync.WaitGroup

	// pollInterval 覆盖 systemPollInterval，测试里调小以免等 5 秒。
	pollInterval time.Duration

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

// Configure 更新设置。运行中只允许改模式（每条新连接都会重读一次）。
func (h *Hotspot) Configure(s HotspotSettings) HotspotSettings {
	s = s.Normalize()
	h.mu.Lock()
	h.settings = s
	h.state.Mode = s.Mode
	h.mu.Unlock()
	return s
}

// State 汇总一次快照。
func (h *Hotspot) State() HotspotState {
	h.mu.RLock()
	st := h.state
	red := h.redirect
	h.mu.RUnlock()

	// 系统热点状态是"外部事实"，每次现查：用户可能刚在系统设置里关掉它。
	info, on := h.backend.SystemActive()
	st.Supported = h.backend.Supported()
	st.SystemHotspot = on
	if st.Running {
		st.Adapter = info.Adapter
		if st.Gateway == "" && on {
			st.Gateway = info.Gateway.String()
		}
	}

	st.Connections = h.conns.Load()
	st.BytesUp = h.up.Load()
	st.BytesDown = h.down.Load()
	if red != nil {
		st.Clients = redirectClients(red)
		st.Stats = redirectStats(red)
	}
	return st
}

// Attach 在已经开着的系统热点上接管流量。
//
// 热点不在这一步开启：没开就直接失败，让用户去系统设置里开。程序开的
// 热点会随程序退出而消失，用户手机上会莫名其妙断网；由系统托管就没这问题。
func (h *Hotspot) Attach() error {
	h.mu.Lock()
	if h.state.Running {
		h.mu.Unlock()
		return nil
	}
	s := h.settings
	h.state.Error = ""
	h.state.Note = ""
	h.mu.Unlock()

	info, ok := h.backend.SystemActive()
	if !ok {
		h.fail(errSystemHotspotOff)
		return errSystemHotspotOff
	}

	addr := net.JoinHostPort(info.Gateway.String(), fmt.Sprint(HotspotListenPort))
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		h.fail(fmt.Errorf("监听 %s 失败：%w（端口可能被占用）", addr, err))
		return err
	}

	ctx, cancel := context.WithCancel(context.Background())
	h.mu.Lock()
	prev := h.state
	h.settings = s
	h.ln = ln
	h.cancel = cancel
	h.state = HotspotState{
		Running:       true,
		Mode:          s.Mode,
		Adapter:       info.Adapter,
		Gateway:       info.Gateway.String(),
		SystemHotspot: true,
		Supported:     h.backend.Supported(),
		// 保留中间态：驱动还没装好，界面不该在这几秒里把按钮放回去。
		Busy:  prev.Busy,
		Phase: prev.Phase,
	}
	h.mu.Unlock()

	h.wg.Add(3)
	go h.serve(ctx, ln)
	go h.reapNAT(ctx)
	go h.watchSystem(ctx)

	red, rerr := h.backend.Attach(h.nat, info, HotspotListenPort)
	if rerr != nil {
		// 监听起来了但流量没接管：不能留着 running=true 骗人——设备连着热点
		// 能上网，但走的是 ICS 直连，页面上却显示"接管中"。撤销监听，把失败
		// 写进 Error（接口 ok:false、界面飘红），Note 只放操作指引。
		h.mu.Lock()
		h.state.Note = "请确认程序以管理员身份运行（启动时会有 UAC 提示），" +
			"再点一次「开始接管」"
		h.mu.Unlock()
		h.teardown()
		h.wg.Wait()
		h.nat.reset()
		h.fail(rerr)
		return rerr
	} else {
		h.mu.Lock()
		if h.state.Running {
			h.redirect = red
		} else {
			// 装驱动的这几秒里用户已经点了「停止接管」：句柄不能挂上去，
			// 否则 teardown 早就跑完了，这个句柄没人关。
			_ = red.Close()
		}
		h.mu.Unlock()
	}
	return nil
}

// Detach 撤销接管。系统热点不受影响——它本来就不是本程序开的。
func (h *Hotspot) Detach() error {
	h.mu.Lock()
	wasRunning := h.state.Running
	h.mu.Unlock()
	if !wasRunning {
		return nil
	}
	h.teardown()
	h.wg.Wait()
	h.nat.reset()
	return nil
}

// teardown 释放监听、接管与 NAT 表。不发 wg.Wait：watchSystem 自己也要走
// 这条路径，在那里等 wg 会等自己，直接死锁。
func (h *Hotspot) teardown() {
	h.mu.Lock()
	red := h.redirect
	ln := h.ln
	cancel := h.cancel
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
}

// AttachAsync 在后台接管。装防火墙规则 + 开驱动要几秒，同步做会让界面的
// HTTP 请求先超时，用户看到"失败"但其实正在接管。
func (h *Hotspot) AttachAsync() bool {
	h.mu.Lock()
	if h.busy || h.state.Running {
		h.mu.Unlock()
		return false
	}
	h.busy = true
	h.state.Busy, h.state.Phase = true, "attaching"
	h.state.Error = ""
	h.state.Note = ""
	h.mu.Unlock()

	go func() {
		err := h.Attach()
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

// DetachAsync 在后台撤销接管。
func (h *Hotspot) DetachAsync() bool {
	h.mu.Lock()
	if h.busy || !h.state.Running {
		h.mu.Unlock()
		return false
	}
	h.busy = true
	h.state.Busy, h.state.Phase = true, "detaching"
	h.mu.Unlock()

	go func() {
		_ = h.Detach()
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

	// 只读一次就够：TLS ClientHello / HTTP 请求头通常已经随第一个包到达。
	// 用 bufio.Peek(sniffLimit) 会一直阻塞到缓冲区凑满 4096 字节或超时，
	// 而客户端正等着服务端回 hello，不会再发数据——每条连接都会白等 15 秒
	// 才拨上游。读到的字节要回放给上游，否则 ClientHello 会被吞掉。
	head := make([]byte, sniffLimit)
	_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	headN, _ := conn.Read(head)
	head = head[:headN]
	sniffed := Sniff(head)
	upstreamReader := io.MultiReader(bytes.NewReader(head), conn)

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
		n, _ := io.Copy(&countWriter{w: upstream, n: &nUp}, upstreamReader)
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

// watchSystem 盯着系统热点。用户在系统设置里把它关掉时，这里主动收摊：
// 留着一个只监听 192.168.137.1 的端口没有意义，界面还会一直显示"接管中"。
func (h *Hotspot) watchSystem(ctx context.Context) {
	defer h.wg.Done()
	interval := h.pollInterval
	if interval <= 0 {
		interval = systemPollInterval
	}
	t := time.NewTicker(interval)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			if _, ok := h.backend.SystemActive(); ok {
				continue
			}
			// 先把原因写进 Note 再 teardown：teardown 会把 Running 置 false，
			// 界面/测试看到状态翻转时就必须已经能读到这条说明。
			h.mu.Lock()
			if h.state.Error == "" {
				h.state.Note = "系统「移动热点」已关闭，接管已停止。重新打开热点后点一次「开始接管」即可。"
			}
			h.mu.Unlock()
			h.teardown()
			return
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
// 点了「开始接管」再看一句 WinDivertOpen 失败。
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
	Action    *string `json:"action"` // attach | detach（start / stop 是同义旧名）
	Mode      *string `json:"mode"`
	AutoStart *bool   `json:"autoStart"`
}

// HandleHotspot 是控制接口的 /api/hotspot：GET 取状态，POST 改设置或接管/撤销。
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
		if req.AutoStart != nil {
			s.AutoStart = *req.AutoStart
		}
		h.Configure(s)

		if req.Action != nil {
			switch *req.Action {
			case "attach", "start":
				h.AttachAsync()
			case "detach", "stop":
				h.DetachAsync()
			default:
				writeJSON(w, map[string]interface{}{
					"ok": false, "error": "action 只能是 attach 或 detach"})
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

// AutoStart 在核心启动时按插件配置决定要不要直接把接管拉起来。
// 系统热点没开时静默跳过——开机自启时用户往往还没开热点，报错只是噪音。
func (h *Hotspot) AutoStart() error {
	s, ok := h.settingsFromPlugin()
	if !ok {
		return nil
	}
	h.Configure(s)
	if !s.AutoStart {
		return nil
	}
	if _, on := h.backend.SystemActive(); !on {
		return nil
	}
	return h.Attach()
}
