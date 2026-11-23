package core

import (
	"net"
	"sync"
	"testing"
	"time"
)

// 这里用假后端验证状态机：真后端要 WinRT + WinDivert，跑不了单元测试。
type fakeBackend struct {
	mu      sync.Mutex
	enabled bool
	gate    chan struct{} // 非 nil 时 Enable 阻塞，用来观察 busy 中间态
}

func (f *fakeBackend) Prepare(string) (hotspotNetInfo, error) {
	return hotspotNetInfo{Adapter: "fake-wifi"}, nil
}

func (f *fakeBackend) Enable(string, string) error {
	if f.gate != nil {
		<-f.gate
	}
	f.mu.Lock()
	f.enabled = true
	f.mu.Unlock()
	return nil
}

func (f *fakeBackend) Disable() error {
	f.mu.Lock()
	f.enabled = false
	f.mu.Unlock()
	return nil
}

func (f *fakeBackend) Gateway() (net.IP, error) { return net.IPv4(127, 0, 0, 1), nil }

func (f *fakeBackend) StartRedirect(*natTable, net.IP, int) (redirector, error) {
	return fakeRedirector{}, nil
}

func (f *fakeBackend) isEnabled() bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.enabled
}

type fakeRedirector struct{}

func (fakeRedirector) Close() error { return nil }

func newFakeHotspot(be hotspotBackend) *Hotspot {
	return &Hotspot{backend: be, nat: newNATTable()}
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

func TestStartAsyncMarksBusyThenRunning(t *testing.T) {
	be := &fakeBackend{gate: make(chan struct{})}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Stop() })

	if !h.StartAsync() {
		t.Fatal("空闲状态下的首次启动应该被接受")
	}
	st := h.State()
	if !st.Busy || st.Phase != "starting" {
		t.Fatalf("启动中应报 busy/starting，实际 %+v", st)
	}
	if h.StartAsync() {
		t.Fatal("busy 期间的重复启动应被拒绝，否则会开出两个热点")
	}

	close(be.gate)
	st = waitState(t, h, "等待热点启动", func(s HotspotState) bool { return s.Running && !s.Busy })
	if !be.isEnabled() {
		t.Fatal("后端应该已被 Enable")
	}
	if st.Gateway != "127.0.0.1" {
		t.Fatalf("网关应回填后端返回值，实际 %q", st.Gateway)
	}
	if st.Phase != "" {
		t.Fatalf("启动完成后 phase 应清空，实际 %q", st.Phase)
	}
}

func TestStartFailureSurfacesError(t *testing.T) {
	be := &failingBackend{}
	h := newFakeHotspot(be)
	t.Cleanup(func() { _ = h.Stop() })

	h.StartAsync()
	st := waitState(t, h, "等待失败落地", func(s HotspotState) bool { return !s.Busy })
	if st.Running {
		t.Fatal("开了失败的热点不该显示运行中")
	}
	if st.Error == "" {
		t.Fatal("失败原因要带出来，界面靠它提示用户")
	}
}

func TestStopAsyncReleasesListenerAndNAT(t *testing.T) {
	be := &fakeBackend{}
	h := newFakeHotspot(be)
	h.nat.put(net.IPv4(127, 0, 0, 2), 12345, net.IPv4(1, 2, 3, 4), 443)

	h.StartAsync()
	waitState(t, h, "等待热点启动", func(s HotspotState) bool { return s.Running })

	if !h.StopAsync() {
		t.Fatal("运行中的热点应该能被关闭")
	}
	st := waitState(t, h, "等待热点关闭", func(s HotspotState) bool { return !s.Running && !s.Busy })
	if st.Running {
		t.Fatal("关闭后 running 应为 false")
	}
	if be.isEnabled() {
		t.Fatal("关闭后应调后端的 Disable 恢复网卡")
	}
	if n := h.nat.size(); n != 0 {
		t.Fatalf("关闭后 NAT 表应清空，实际还剩 %d 条", n)
	}
}

func TestStopOnIdleIsNoop(t *testing.T) {
	h := newFakeHotspot(&fakeBackend{})
	if h.StopAsync() {
		t.Fatal("没在跑的时候不需要启动关闭流程")
	}
}

type failingBackend struct{ fakeBackend }

func (f *failingBackend) Enable(string, string) error { return errNoTether }

var errNoTether = &net.AddrError{Err: "无法开启移动热点", Addr: "wifi"}
