package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"steamboostchain/internal/core"
)

func TestGUIServer(t *testing.T) {
	dir := t.TempDir()
	cfg, err := core.LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}

	fakeCore := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"ok":true,"events":[],"stats":{},"config":{}}`)
	}))
	defer fakeCore.Close()
	cfg.ControlListen = strings.TrimPrefix(fakeCore.URL, "http://")

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	ln.Close()
	cfg.GuiListen = fmt.Sprintf("127.0.0.1:%d", port)

	state := newAppState(cfg)
	if err := startGUIServer(state); err != nil {
		t.Fatal(err)
	}

	base := "http://" + cfg.GuiListen
	var body []byte
	for i := 0; i < 40; i++ {
		resp, err := http.Get(base + "/")
		if err == nil {
			body, _ = io.ReadAll(resp.Body)
			resp.Body.Close()
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	if !strings.Contains(string(body), "Steam Boost Chain") || !strings.Contains(string(body), "规则管理") {
		t.Fatalf("GUI page missing expected content (%d bytes)", len(body))
	}
	if !strings.Contains(string(body), "刷新网页进程") || !strings.Contains(string(body), "staleWarn") {
		t.Error("GUI page missing stale-Steam refresh affordance")
	}
	if strings.Contains(string(body), "打开监视面板") || strings.Contains(string(body), "btnOpen") {
		t.Error("GUI page still contains the removed monitor-panel button")
	}
	if !strings.Contains(string(body), "f-upstream-on") || !strings.Contains(string(body), "启用上游代理") {
		t.Error("GUI page missing upstream enable checkbox")
	}
	if strings.Contains(string(body), "直连（不设代理）") {
		t.Error("GUI page still has the direct option in protocol dropdown")
	}
	if !strings.Contains(string(body), "/icon.png") {
		t.Error("GUI page missing app icon reference")
	}
	// Sidebar brand: Steam wordmark logo + "Boost Chain" (not the old bare icon).
	if !strings.Contains(string(body), `class="steam-mark"`) || !strings.Contains(string(body), "Boost<br>Chain") {
		t.Error("GUI sidebar missing Steam logo + Boost Chain wordmark")
	}
	// Game accelerator page. Game names/hosts come from /api/config at runtime,
	// so the static page only has to carry the shell and the two feature labels.
	for _, want := range []string{`id="page-games"`, "游戏加速", "renderGames", "saveGame",
		"data-gamecard", "登录成功之前", "直连 · 始终生效", "data-hits", "game:"} {
		if !strings.Contains(string(body), want) {
			t.Errorf("GUI games page missing %q", want)
		}
	}

	// About page: version, recommended app, sponsor entry.
	for _, want := range []string{`id="page-about"`, "关于", "v1.0.0", "SteamPatchLibrary",
		"gitlab.com/wknet1988/steampatchlibrary", "赞助支持", "/sponsor/alipay.png", "/sponsor/wechat.png"} {
		if !strings.Contains(string(body), want) {
			t.Errorf("GUI about page missing %q", want)
		}
	}

	for _, path := range []string{"/icon.png", "/sponsor/alipay.png", "/sponsor/wechat.png", "/api/state", "/core/api/events"} {
		resp, err := http.Get(base + path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		if resp.StatusCode != http.StatusOK {
			t.Errorf("GET %s: status %d", path, resp.StatusCode)
		}
		if strings.HasSuffix(path, ".png") && !strings.HasPrefix(resp.Header.Get("Content-Type"), "image/png") {
			t.Errorf("GET %s: content type %q", path, resp.Header.Get("Content-Type"))
		}
		resp.Body.Close()
	}

	resp, err := http.Get(base + "/api/state")
	if err != nil {
		t.Fatal(err)
	}
	var st map[string]interface{}
	_ = json.NewDecoder(resp.Body).Decode(&st)
	resp.Body.Close()
	if _, ok := st["steamLaunched"]; !ok {
		t.Error("/api/state missing steamLaunched field")
	}

	// The GUI must not need to write system proxy settings to serve its UI.
	if _, err := os.Stat(cfg.ConfigPath); err != nil {
		t.Errorf("config file missing: %v", err)
	}
}
