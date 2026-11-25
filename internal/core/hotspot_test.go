package core

import (
	"errors"
	"net"
	"strings"
	"sync"
	"testing"
	"time"
)

// 这里用假后端验证状态机：真后端要 ICS 热点 + WinDivert，跑不了单元测试。
type fakeBackend struct {
	mu        sync.Mutex
	active    bool          // 系统「移动热点」是否开着
	attached  bool          // 是否已装上重定向
	gate      chan struct{} // 非 nil 时 Attach 阻塞，用来观察 busy 中间态
	attachErr error
}

func (f *fakeBackend) Supported() bool { return true }

func (f *fakeBackend) SystemActive() (hotspotNetInfo, bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if !f.active {
		return hotspotNetInfo{}, false
	}
	return hotspotNetInfo{Adapter: "fake-wifi", Gateway: net.IPv4(127, 0, 0, 1)}, true
}

func (f *fakeBackend) Attach(*natTable, hotspotNetInfo, int) (redirector, error) {
	if f.gate != nil {
		<-f.gate
	}
	if f.attachErr != nil {
		return nil, f.attachErr
	}
	f.mu.Lock()
	f.attached = true
	f.mu.Unlock()
	return fakeRedirector{}, nil
}

func (f *fakeBackend) setActive(on bool) {
	f.mu.Lock()
	f.active = on
	f.mu.Unlock()
}

func (f *fakeBackend) isAttached() bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.attached
}

type fakeRedirector struct{}

func (fakeRedirector) Close() error { return nil }

func newFakeHotspot(be hotspotBackend) *Hotspot {
	return &Hotspot{backend: be, nat: newNATTable(), pollInterval: 20 * time.Millisecond}
}

// waitState 轮询到条件成立或超时，避免用固定 sleep 撑时长。
func waitState(t *testing.T, h *Hotspot, what string, ok func(HotspotState) bool) HotspotState {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		st := h.State()
		if ok(st) {
			return st
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("%s：5 秒内状态没变过来，最后状态 %+v", what, h.State())
	return HotspotState{}
}

func TestAttachAsyncMarksBusyThenRunning(t *testing.T) {
	be := &fakeBackend{active: true, gate: make(chan struct{})}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Detach() })

	if !h.AttachAsync() {
		t.Fatal("空闲状态下的首次接管应该被接受")
	}
	st := h.State()
	if !st.Busy || st.Phase != "attaching" {
		t.Fatalf("接管中应报 busy/attaching，实际 %+v", st)
	}
	if h.AttachAsync() {
		t.Fatal("busy 期间的重复接管应被拒绝，否则会装两套重定向")
	}

	close(be.gate)
	st = waitState(t, h, "等待接管完成", func(s HotspotState) bool { return s.Running && !s.Busy })
	if !be.isAttached() {
		t.Fatal("后端应该已被 Attach")
	}
	if st.Gateway != "127.0.0.1" {
		t.Fatalf("网关应回填后端返回值，实际 %q", st.Gateway)
	}
	if !st.SystemHotspot {
		t.Fatal("系统热点开着时 state.systemHotspot 应为 true，界面靠它切换按钮文案")
	}
	if st.Phase != "" {
		t.Fatalf("接管完成后 phase 应清空，实际 %q", st.Phase)
	}
}

func TestAttachWithoutSystemHotspotFails(t *testing.T) {
	be := &fakeBackend{active: false}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Detach() })

	h.AttachAsync()
	st := waitState(t, h, "等待失败落地", func(s HotspotState) bool { return !s.Busy })
	if st.Running {
		t.Fatal("系统热点没开时不该显示接管中")
	}
	// 文案必须指向系统设置，这是最常见的失败原因。
	if !strings.Contains(st.Error, "移动热点") {
		t.Fatalf("失败原因要点明系统热点没开，实际 %q", st.Error)
	}
	if be.isAttached() {
		t.Fatal("系统热点没开时不该装重定向")
	}
}

func TestAttachBackendFailureRollsBack(t *testing.T) {
	be := &fakeBackend{active: true, attachErr: errors.New("WinDivertOpen 失败")}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Detach() })

	h.AttachAsync()
	st := waitState(t, h, "等待失败落地", func(s HotspotState) bool { return !s.Busy && s.Error != "" })
	// 接管没挂上时设备仍在走 ICS 直连，绝不能显示"运行中"。
	if st.Running {
		t.Fatal("驱动打不开时不该留在运行中状态")
	}
	if !strings.Contains(st.Error, "WinDivertOpen 失败") {
		t.Fatalf("要把真实失败原因透出，实际 error=%q", st.Error)
	}
	if !strings.Contains(st.Note, "管理员") {
		t.Fatalf("要给出管理员提示，实际 note=%q", st.Note)
	}
	if n := h.nat.size(); n != 0 {
		t.Fatalf("失败后 NAT 表应清空，实际还剩 %d 条", n)
	}
	// 监听器也要撤掉：下次点「开始接管」能重新绑定同一地址。
	ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", "18899"))
	if err != nil {
		t.Fatalf("失败后监听端口应释放：%v", err)
	}
	_ = ln.Close()
}

func TestDetachReleasesListenerAndNAT(t *testing.T) {
	be := &fakeBackend{active: true}
	h := newFakeHotspot(be)
	h.nat.put(net.IPv4(127, 0, 0, 2), 12345, net.IPv4(1, 2, 3, 4), 443)

	h.AttachAsync()
	waitState(t, h, "等待接管完成", func(s HotspotState) bool { return s.Running })

	if !h.DetachAsync() {
		t.Fatal("接管中的热点应该能被撤销")
	}
	st := waitState(t, h, "等待撤销完成", func(s HotspotState) bool { return !s.Running && !s.Busy })
	if st.Running {
		t.Fatal("撤销后 running 应为 false")
	}
	if n := h.nat.size(); n != 0 {
		t.Fatalf("撤销后 NAT 表应清空，实际还剩 %d 条", n)
	}
	// 系统热点是用户开的，撤销接管不能动它。
	if !be.active {
		t.Fatal("撤销接管不该关闭系统热点")
	}
}

func TestDetachOnIdleIsNoop(t *testing.T) {
	h := newFakeHotspot(&fakeBackend{})
	if h.DetachAsync() {
		t.Fatal("没在接管的时候不需要走撤销流程")
	}
}

func TestSystemHotspotGoneStopsAttach(t *testing.T) {
	be := &fakeBackend{active: true}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Detach() })

	h.AttachAsync()
	waitState(t, h, "等待接管完成", func(s HotspotState) bool { return s.Running })

	// 用户在系统设置里关掉了移动热点。
	be.setActive(false)
	st := waitState(t, h, "等待自动收摊", func(s HotspotState) bool { return !s.Running })
	if !strings.Contains(st.Note, "已关闭") {
		t.Fatalf("自动收摊要给出原因，实际 note=%q", st.Note)
	}
}
