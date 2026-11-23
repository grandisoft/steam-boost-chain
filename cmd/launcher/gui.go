package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os/exec"
	"strings"
	"sync"
	"time"

	"steamboostchain/internal/core"
)

// appState is shared between the launcher and the GUI handlers.
type appState struct {
	mu              sync.RWMutex
	cfg             *core.Config
	steamCmd        *exec.Cmd
	steamPath       string
	steamOverride   string
	steamDone       chan error
	proxyConfigured bool
	startedAt       time.Time
	quit            chan struct{}
	quitOnce        sync.Once
}

func newAppState(cfg *core.Config) *appState {
	return &appState{cfg: cfg, startedAt: time.Now(), quit: make(chan struct{}), steamDone: make(chan error, 1)}
}

func (s *appState) requestQuit() {
	s.quitOnce.Do(func() { close(s.quit) })
}

func (s *appState) steamRunning() bool {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.steamCmd != nil && s.steamCmd.ProcessState == nil
}

func (s *appState) startSteam() (string, error) {
	s.mu.Lock()
	if s.steamCmd != nil && s.steamCmd.ProcessState == nil {
		s.mu.Unlock()
		return "Steam 已在运行", nil
	}
	s.mu.Unlock()

	s.mu.RLock()
	override := s.steamOverride
	s.mu.RUnlock()
	path := override
	var err error
	if path == "" {
		path, err = detectSteam()
		if err != nil {
			return "", err
		}
	}
	cmd := exec.Command(path)
	cmd.Env = steamEnv(s.cfg)
	cmd.Stdout = nil
	cmd.Stderr = nil
	prepareCmd(cmd)
	if err := cmd.Start(); err != nil {
		return "", err
	}
	s.mu.Lock()
	s.steamCmd = cmd
	s.steamPath = path
	s.mu.Unlock()
	go func() {
		err := cmd.Wait()
		s.mu.Lock()
		s.steamCmd = nil
		s.mu.Unlock()
		s.steamDone <- err
	}()
	return path, nil
}

func (s *appState) stopSteam() error {
	s.mu.RLock()
	cmd := s.steamCmd
	s.mu.RUnlock()
	if cmd == nil || cmd.Process == nil {
		return fmt.Errorf("Steam 未在运行")
	}
	return cmd.Process.Kill()
}

// startGUIServer serves the desktop UI and proxies calls to the core API.
func startGUIServer(state *appState) error {
	target, err := url.Parse("http://" + state.cfg.ControlListen)
	if err != nil {
		return err
	}
	proxy := httputil.NewSingleHostReverseProxy(target)
	mux := http.NewServeMux()

	mux.HandleFunc("/icon.png", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "image/png")
		w.Header().Set("Cache-Control", "public, max-age=3600")
		_, _ = w.Write(appIconPNG)
	})
	// Sponsor QR codes live on the "关于" page; served from the embedded
	// copies so a portable build needs no extra files next to the exe.
	for path, image := range map[string][]byte{
		"/sponsor/alipay.png": sponsorAlipayPNG,
		"/sponsor/wechat.png": sponsorWechatPNG,
	} {
		path, image := path, image
		mux.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "image/png")
			w.Header().Set("Cache-Control", "public, max-age=86400")
			_, _ = w.Write(image)
		})
	}
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = fmt.Fprint(w, guiHTML)
	})
	mux.Handle("/core/", http.StripPrefix("/core", proxy))

	mux.HandleFunc("/api/state", func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		launched := state.steamCmd != nil && state.steamCmd.ProcessState == nil
		resp := map[string]interface{}{
			"steamRunning":    launched || isSteamRunning(),
			"steamLaunched":   launched,
			"steamPath":       state.steamPath,
			"proxyConfigured": state.proxyConfigured,
			"uptime":          time.Since(state.startedAt).Milliseconds(),
			"guiListen":       state.cfg.GuiListen,
			"controlListen":   state.cfg.ControlListen,
		}
		state.mu.RUnlock()
		writeGUIJSON(w, resp)
	})

	coreBase := "http://" + state.cfg.ControlListen
	mux.HandleFunc("/api/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			resp, err := http.Get(coreBase + "/api/config")
			if err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			defer resp.Body.Close()
			var d map[string]interface{}
			if err := json.NewDecoder(resp.Body).Decode(&d); err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			d["autostartEffective"] = isAutoStartEnabled(mustExecutable())
			d["exePath"] = mustExecutable()
			writeGUIJSON(w, d)
		case http.MethodPut:
			var patch core.ConfigPatch
			if err := json.NewDecoder(r.Body).Decode(&patch); err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			data, _ := json.Marshal(patch)
			req, _ := http.NewRequest(http.MethodPut, coreBase+"/api/config", bytes.NewReader(data))
			req.Header.Set("Content-Type", "application/json")
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			defer resp.Body.Close()
			out, _ := io.ReadAll(resp.Body)
			if patch.Autostart != nil {
				if err := setAutoStart(*patch.Autostart, mustExecutable()); err != nil {
					writeGUIJSON(w, map[string]interface{}{"ok": false, "error": "配置已保存，但设置开机自启失败: " + err.Error()})
					return
				}
			}
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			_, _ = w.Write(out)
		default:
			http.Error(w, "GET or PUT required", http.StatusMethodNotAllowed)
		}
	})

	mux.HandleFunc("/api/steam", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST required", http.StatusMethodNotAllowed)
			return
		}
		var body struct {
			Action string `json:"action"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		switch body.Action {
		case "start":
			path, err := state.startSteam()
			if err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			writeGUIJSON(w, map[string]interface{}{"ok": true, "steamPath": path})
		case "stop":
			if err := state.stopSteam(); err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			writeGUIJSON(w, map[string]interface{}{"ok": true})
		case "restart":
			// Full restart: kills the Steam client and relaunches it.
			killed := killSteamProcesses()
			time.Sleep(800 * time.Millisecond)
			path, err := state.startSteam()
			if err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			writeGUIJSON(w, map[string]interface{}{"ok": true, "steamPath": path, "killed": killed})
		case "refresh-web":
			// Lightweight: only restart the CEF web helpers. Steam relaunches
			// them automatically, so login and game sessions are untouched.
			if err := configureProxy(state.cfg); err != nil {
				writeGUIJSON(w, map[string]interface{}{"ok": false, "error": "系统代理刷新失败: " + err.Error()})
				return
			}
			killed := killSteamWebHelpers()
			if killed == 0 {
				writeGUIJSON(w, map[string]interface{}{"ok": true, "killed": 0,
					"note": "已重新广播代理设置，未发现网页进程需要重启"})
				return
			}
			time.Sleep(700 * time.Millisecond)
			writeGUIJSON(w, map[string]interface{}{"ok": true, "killed": killed})
		default:
			writeGUIJSON(w, map[string]interface{}{"ok": false, "error": "unknown action"})
		}
	})

	mux.HandleFunc("/api/app", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST required", http.StatusMethodNotAllowed)
			return
		}
		var body struct {
			Action string `json:"action"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		switch body.Action {
		case "open":
			openGUIWindow(guiURL(state.cfg))
			writeGUIJSON(w, map[string]interface{}{"ok": true})
		case "hide":
			// Browser window closes itself; the process and tray icon stay alive.
			writeGUIJSON(w, map[string]interface{}{"ok": true})
		case "quit":
			writeGUIJSON(w, map[string]interface{}{"ok": true})
			go func() {
				time.Sleep(200 * time.Millisecond)
				state.requestQuit()
			}()
		default:
			writeGUIJSON(w, map[string]interface{}{"ok": false, "error": "unknown action"})
		}
	})

	srv := &http.Server{Addr: state.cfg.GuiListen, Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	ln, err := net.Listen("tcp", state.cfg.GuiListen)
	if err != nil {
		return err
	}
	go func() { _ = srv.Serve(ln) }()
	return nil
}

const guiWindowSize = "1280,720" // 16:9

// appVersion is the single human-facing version string: it shows up in the
// sidebar footer and on the GUI "关于" page.
//
// 主版本号固定 1.0.0：还在开发期，功能与插件模型随时会动，出包靠「通道 + 序号」
// 区分（channel / buildSerial 由 build.sh 通过 -ldflags -X 注入，与 Windows 界面
// 读的 app/sbs/paths.py 是同一个计数）。
const appVersion = "1.0.0"

var (
	channel     = "alpha"
	buildSerial = ""
)

func versionString() string {
	if buildSerial == "" {
		return appVersion
	}
	return appVersion + "-" + channel + "-" + buildSerial
}

func guiURL(cfg *core.Config) string {
	return "http://" + cfg.GuiListen + "/"
}

func writeGUIJSON(w http.ResponseWriter, v interface{}) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_ = json.NewEncoder(w).Encode(v)
}

// guiHTMLTmpl is the desktop UI as a single self-contained page. {{VERSION}}
// is filled in once below so the version string lives in exactly one place.
const guiHTMLTmpl = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Steam Boost Chain</title>
<link rel="icon" type="image/png" href="/icon.png">
<style>
:root{--bg:#0d0f14;--side:#12151c;--panel:#171b23;--panel2:#1e232d;--line:#282e3a;--fg:#e8eaf0;--muted:#8d96a8;--blue:#5aa9ff;--green:#4ec9a0;--red:#ff6b6b;--amber:#f5a623;--purple:#a78bfa}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.55 -apple-system,"Segoe UI",system-ui,"Microsoft YaHei",sans-serif;overflow:hidden}
.app{display:flex;height:100vh}
.side{width:230px;flex:none;background:var(--side);border-right:1px solid var(--line);display:flex;flex-direction:column;padding:20px 14px}
.logo{display:flex;align-items:center;gap:10px;padding:2px 6px 20px}
.logo .steam-mark{height:22px;width:auto;flex:none;display:block}
.logo .brand{font-size:12px;font-weight:700;letter-spacing:1.6px;line-height:1.22;text-transform:uppercase;color:var(--fg)}
.nav{display:flex;flex-direction:column;gap:4px}
.nav button{display:flex;align-items:center;gap:11px;width:100%;padding:10px 12px;border:0;border-radius:8px;background:transparent;color:var(--muted);font:inherit;cursor:pointer;text-align:left}
.nav button:hover{background:#1a1f28;color:var(--fg)}
.nav button.on{background:#1d2a3d;color:#cfe4ff}
.nav .ico{width:18px;text-align:center;font-size:15px}
.side-foot{margin-top:auto;padding:12px 10px;border-top:1px solid var(--line);color:var(--muted);font-size:11px;line-height:1.7}
.side-foot .ver{color:#6f7888}
.status-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--green);margin-right:7px;box-shadow:0 0 8px var(--green)}
.main{flex:1;display:flex;flex-direction:column;min-width:0}
.top{height:60px;flex:none;border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 26px;gap:12px;background:#101319}
.top h2{margin:0;font-size:15px;font-weight:650}
.top .spacer{flex:1}
.btn{background:var(--panel2);border:1px solid var(--line);color:var(--fg);padding:7px 12px;border-radius:7px;cursor:pointer;font:inherit}
.btn:hover{border-color:var(--blue)}
.btn.primary{background:#2563eb;border-color:#2563eb;color:#fff}
.btn.primary:hover{background:#3b82f6}
.btn.danger{color:#ffb4b4}
.content{flex:1;overflow:auto;padding:24px 26px}
.page{display:none}.page.on{display:block}
h3{font-size:14px;margin:0 0 14px;font-weight:650;letter-spacing:.2px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-bottom:20px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.card .k{color:var(--muted);font-size:11px;letter-spacing:.5px;text-transform:uppercase}
.card .v{font-size:26px;font-weight:680;margin-top:6px;font-variant-numeric:tabular-nums}
.card.proxy .v{color:var(--red)}.card.direct .v{color:var(--green)}.card.block .v{color:var(--amber)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:20px;margin-bottom:18px}
.panel p{color:var(--muted);margin:0 0 12px}
.flow{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:8px 0}
.node{background:var(--panel2);border:1px solid var(--line);border-radius:9px;padding:10px 14px;min-width:110px;text-align:center}
.node b{display:block;font-size:13px}.node small{color:var(--muted);font-size:11px}
.node.hl{border-color:#3b82f6;background:#1c2b42}
.node.ok{border-color:#2f7d63;background:#17322b}
.arrow{color:var(--muted);font-size:18px}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
label{display:block;color:var(--muted);font-size:12px;margin-bottom:6px}
input,select,textarea{width:100%;background:#0f1218;border:1px solid var(--line);color:var(--fg);border-radius:8px;padding:9px 11px;font:inherit}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--blue)}
textarea{font-family:ui-monospace,Consolas,monospace;font-size:12px;line-height:1.6;min-height:280px;resize:vertical}
.field{max-width:620px;margin-bottom:16px}
.hint{color:var(--muted);font-size:11px;margin-top:5px}
.toolbar{display:flex;gap:8px;align-items:center;margin-bottom:14px;flex-wrap:wrap}
.tag{display:inline-block;padding:2px 8px;border-radius:5px;font-size:11px;font-weight:600}
.tag.proxy{background:rgba(255,107,107,.15);color:var(--red)}
.tag.direct{background:rgba(78,201,160,.14);color:var(--green)}
.tag.block{background:rgba(245,166,35,.15);color:var(--amber)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th{text-align:left;color:var(--muted);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.4px;padding:9px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid #20252e;white-space:nowrap}
tr:last-child td{border-bottom:0}
.path{color:var(--muted);display:inline-block;max-width:380px;overflow:hidden;text-overflow:ellipsis;vertical-align:bottom}
.dim{color:var(--muted)}.rule{color:#86a6cc}
.toast{position:fixed;right:22px;bottom:22px;background:#1d2430;border:1px solid #334159;padding:11px 16px;border-radius:9px;box-shadow:0 10px 30px rgba(0,0,0,.45);opacity:0;transform:translateY(8px);transition:.2s;pointer-events:none;z-index:9}
.toast.show{opacity:1;transform:none}
.toast.err{border-color:#7f3b3b;color:#ffc2c2}
.badge{display:inline-block;padding:3px 9px;border-radius:20px;font-size:11px;background:#1e2b3d;color:#a9cdf7}
.check{display:flex;align-items:center;gap:9px;color:var(--fg);margin:9px 0;font-size:13px}
.check input{width:auto}
.seg{display:flex;gap:10px;align-items:center}
.about-hero{display:flex;align-items:center;gap:16px}
.about-hero .hero-icon{width:56px;height:56px;border-radius:14px;flex:none}
.hero-title{font-size:19px;font-weight:700;letter-spacing:.4px}
.hero-sub{color:var(--muted);font-size:12px;margin-top:4px}
.meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.meta>div{background:var(--panel2);border:1px solid var(--line);border-radius:9px;padding:10px 12px}
.meta span{display:block;color:var(--muted);font-size:11px;margin-bottom:4px}
.meta b{font-size:13px;font-weight:600;word-break:break-all}
.rec{background:linear-gradient(180deg,#1b2a3d,#18202c);border:1px solid #2f4a68;border-radius:10px;padding:16px 18px}
.rec-head{display:flex;align-items:center;gap:9px;font-size:15px;font-weight:650}
.rec p{color:var(--muted);margin:8px 0 14px}
.qrs{display:flex;gap:26px;margin:6px 0 18px;flex-wrap:wrap}
.qrs figure{margin:0;text-align:center}
.qrs img{width:147px;height:147px;background:#fff;border-radius:9px;padding:9px;display:block;image-rendering:pixelated}
.qrs figcaption{color:var(--muted);font-size:11px;margin-top:7px}
.about-foot{color:#6f7888;font-size:11px;text-align:center;padding:4px 0 14px;line-height:1.7}
.game-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:2px}
.game-name{font-size:15px;font-weight:650}
.feat{display:flex;align-items:center;gap:10px;background:var(--panel2);border:1px solid var(--line);border-radius:9px;padding:10px 13px;margin-top:10px}
.feat.on{border-color:#2f6189;background:#18293a}
.feat label{display:flex;align-items:center;gap:9px;color:var(--fg);font-size:13px;margin:0;flex:1;cursor:pointer}
.feat input{width:auto;margin:0}
.feat .hosts{color:var(--muted);font-size:11px;white-space:nowrap}
.feat .hosts b{color:#a9cdf7;font-weight:600}
.feat.lock{background:#171c24;border-style:dashed}
.feat.lock .lock-label{flex:1;color:var(--muted);font-size:13px}
.chip{font-size:10px;line-height:1;padding:5px 9px;border-radius:999px;background:#1d2a36;color:#7fb3e0;border:1px solid #2c4a63;white-space:nowrap}
.domains{margin-top:12px}
.domains summary{cursor:pointer;color:var(--muted);font-size:12px;padding:4px 0}
.domains summary:hover{color:var(--fg)}
.domains label{margin-top:10px}
.domains textarea{min-height:92px;margin-top:6px;font-size:12px}
.tips{margin:0;padding-left:20px;color:var(--muted);font-size:12px;line-height:2}
.tips code{background:#0f1218;border:1px solid var(--line);border-radius:4px;padding:1px 5px;color:#a9cdf7;font-size:11px}
</style></head><body>
<div class="app">
 <aside class="side">
  <div class="logo" title="Steam Boost Chain">
   <svg class="steam-mark" viewBox="0 0 294 89.333" role="img" aria-label="Steam">
    <g fill="#c6c4c1">
     <path d="M44.238,0.601C21,0.601,1.963,18.519,0.154,41.29l23.71,9.803c2.009-1.374,4.436-2.179,7.047-2.179 c0.234,0,0.467,0.008,0.698,0.021l10.544-15.283c0-0.073-0.001-0.144-0.001-0.216c0-9.199,7.483-16.683,16.683-16.683 c9.199,0,16.682,7.484,16.682,16.683c0,9.199-7.483,16.684-16.682,16.684c-0.127,0-0.253-0.003-0.379-0.006l-15.038,10.73 c0.008,0.195,0.015,0.394,0.015,0.592c0,6.906-5.617,12.522-12.522,12.522c-6.061,0-11.129-4.326-12.277-10.055L1.678,56.893 c5.25,18.568,22.309,32.181,42.56,32.181c24.432,0,44.237-19.806,44.237-44.235C88.475,20.406,68.669,0.601,44.238,0.601"/>
     <path d="M27.875,67.723l-5.434-2.245c0.963,2.005,2.629,3.684,4.841,4.606c4.782,1.992,10.295-0.277,12.288-5.063 c0.965-2.314,0.971-4.869,0.014-7.189c-0.955-2.321-2.757-4.131-5.074-5.097c-2.299-0.957-4.762-0.922-6.926-0.105l5.613,2.321 c3.527,1.47,5.195,5.52,3.725,9.047C35.455,67.526,31.402,69.194,27.875,67.723"/>
     <path d="M69.95,33.436c0-6.129-4.986-11.116-11.116-11.116c-6.129,0-11.116,4.987-11.116,11.116 c0,6.13,4.987,11.115,11.116,11.115C64.964,44.55,69.95,39.565,69.95,33.436 M50.502,33.417c0-4.612,3.739-8.35,8.351-8.35 c4.612,0,8.351,3.738,8.351,8.35s-3.739,8.35-8.351,8.35C54.241,41.767,50.502,38.028,50.502,33.417"/>
     <path d="M135.718,30.868l-2.964,5.21c-2.283-1.595-5.377-2.555-8.078-2.555c-3.087,0-4.997,1.278-4.997,3.567 c0,2.781,3.393,3.428,8.436,5.238c5.421,1.917,8.537,4.17,8.537,9.135c0,6.793-5.342,10.608-13.02,10.608 c-3.742,0-8.256-0.966-11.726-3.077l2.162-5.776c2.819,1.489,6.191,2.372,9.197,2.372c4.052,0,5.978-1.495,5.978-3.705 c0-2.529-2.937-3.289-7.678-4.859c-5.403-1.804-9.147-4.171-9.147-9.666c0-6.197,4.963-9.756,12.104-9.756 C129.499,27.604,133.499,29.181,135.718,30.868"/>
     <polygon points="158.888,34.161 158.888,61.5 151.909,61.5 151.909,34.161 141.779,34.161 141.779,28.175 168.988,28.175 168.988,34.161"/>
     <polygon points="183.7,34.143 183.7,41.652 197.056,41.652 197.056,47.638 183.7,47.638 183.7,55.459 199.196,55.459 199.196,61.5 176.723,61.5 176.723,28.175 199.196,28.175 199.196,34.143"/>
     <path d="M214.773,55.03l-2.206,6.471h-7.316l12.495-33.325h7.025L237.619,61.5h-7.563l-2.254-6.471H214.773z M221.219,36.125l-4.551,13.343h9.196L221.219,36.125z"/>
     <polygon points="273.436,41.056 264.316,60.529 260.378,60.529 251.406,41.23 251.406,61.5 244.723,61.5 244.723,28.175 251.391,28.175 262.591,52.231 273.393,28.175 280.119,28.175 280.119,61.5 273.437,61.5"/>
     <path d="M293.611,32.379c0,2.864-2.146,4.649-4.609,4.649c-2.472,0-4.623-1.785-4.623-4.649 c0-2.863,2.151-4.636,4.623-4.636C291.466,27.743,293.611,29.516,293.611,32.379 M285.154,32.379c0,2.396,1.726,3.901,3.848,3.901 c2.114,0,3.833-1.505,3.833-3.901c0-2.403-1.719-3.885-3.833-3.885C286.886,28.494,285.154,29.994,285.154,32.379 M289.066,30.01 c1.195,0,1.597,0.632,1.597,1.315c0,0.626-0.371,1.046-0.823,1.26l1.071,2.007h-0.877l-0.903-1.779H288.2v1.779h-0.73V30.01 H289.066z M288.207,32.142h0.814c0.527,0,0.838-0.331,0.838-0.747c0-0.42-0.223-0.69-0.84-0.69h-0.813V32.142z"/>
    </g>
   </svg>
   <span class="brand">Boost<br>Chain</span>
  </div>
  <nav class="nav">
   <button data-page="overview" class="on"><span class="ico">◈</span>总览</button>
   <button data-page="traffic"><span class="ico">≋</span>流量监视</button>
   <button data-page="games"><span class="ico">⚡</span>游戏加速</button>
   <button data-page="settings"><span class="ico">⚙</span>代理设置</button>
   <button data-page="rules"><span class="ico">≡</span>规则管理</button>
   <button data-page="about"><span class="ico">ⓘ</span>关于</button>
  </nav>
  <div class="side-foot"><span class="status-dot"></span>核心运行中<br><span id="uptime" style="margin-left:15px">—</span><br><span class="ver" style="margin-left:15px">v{{VERSION}}</span></div>
 </aside>
 <div class="main">
  <header class="top">
   <h2 id="title">总览</h2><span class="spacer"></span>
   <span class="badge" id="steamState">检测中…</span>
   <button class="btn" id="btnSteam">启动 Steam</button>
   <button class="btn" id="btnTray">最小化到托盘</button>
   <button class="btn" id="btnClose">关闭窗口</button>
   <button class="btn danger" id="btnQuit">退出</button>
  </header>
  <div class="content">
   <section class="page on" id="page-overview">
    <div class="panel" id="staleWarn" style="display:none;border-color:#7a5c1f;background:#2a2214;margin-bottom:18px">
     <b style="color:var(--amber)">Steam 已在运行，网页进程仍是旧代理配置</b>
     <p style="margin:6px 0 10px">不必重启 Steam：先试「刷新网页进程」，只会重启 Steam 的网页渲染进程，不影响登录和游戏；若无效再完全重启。</p>
     <div class="row">
      <button class="btn primary" id="btnRefreshWeb">刷新网页进程（不重启 Steam）</button>
      <button class="btn" id="btnRestartSteam">完全重启 Steam</button>
     </div>
    </div>
    <div class="cards">
     <div class="card"><div class="k">总请求</div><div class="v" id="s-total">0</div></div>
     <div class="card proxy"><div class="k">走代理（网页）</div><div class="v" id="s-proxy">0</div></div>
     <div class="card direct"><div class="k">直连（下载）</div><div class="v" id="s-direct">0</div></div>
     <div class="card block"><div class="k">已拦截</div><div class="v" id="s-block">0</div></div>
     <div class="card"><div class="k">下行 / 上行</div><div class="v" id="s-bytes">0 / 0</div></div>
    </div>
    <div class="panel">
     <h3>当前链路</h3>
     <div class="flow">
      <div class="node"><b>Steam 客户端</b><small>网页请求</small></div><span class="arrow">→</span>
      <div class="node hl"><b>本地代理</b><small id="localAddr">—</small></div><span class="arrow">→</span>
      <div class="node ok"><b id="upstreamNode">直连</b><small>上游代理</small></div>
     </div>
     <p style="margin-top:14px">游戏下载与 CDN 域名被强制判为 <b style="color:var(--green)">DIRECT</b>，不会进入代理；未知域名同样默认直连。</p>
    </div>
    <div class="panel">
     <h3>快速操作</h3>
     <div class="row">
      <button class="btn primary" id="qSteam">启动 / 重启 Steam</button>
      <button class="btn" id="qSettings">设置上游代理</button>
      <button class="btn" id="qTraffic">查看实时流量</button>
     </div>
    </div>
   </section>

   <section class="page" id="page-traffic">
    <div class="toolbar">
     <button class="btn on" data-f="all">全部</button>
     <button class="btn" data-f="proxy">代理</button>
     <button class="btn" data-f="direct">直连</button>
     <button class="btn" data-f="block">拦截</button>
     <span class="dim" style="margin-left:auto">每 1 秒刷新 · 显示最近 150 条</span>
    </div>
    <div class="panel" style="padding:0;overflow:auto">
     <table><thead><tr><th>时间</th><th>走向</th><th>目标</th><th>请求</th><th>状态</th><th>流量</th><th>耗时</th><th>规则</th><th>模式</th></tr></thead>
     <tbody id="rows"><tr><td colspan="9" class="dim" style="padding:28px;text-align:center">等待请求…</td></tr></tbody></table>
    </div>
   </section>

   <section class="page" id="page-games">
    <div class="panel">
     <h3>游戏加速</h3>
     <p>勾选后，游戏在<b>登录成功之前</b>发出的全部请求（启动器、公告、版本索引、SDK、账号与网关接口）都走上游代理；<b>下载与更新</b>固定直连，不占代理带宽。</p>
     <div class="hint" id="gamesHint">—</div>
    </div>
    <div id="gameList"></div>
    <div class="panel">
     <h3>使用说明</h3>
     <ul class="tips">
      <li>加速只对<b>走系统代理</b>的进程生效；若启动器有独立的网络设置，请在里面选择「使用系统代理」。</li>
      <li>游戏请求按厂商域名整体代理（如 <code>*.hoyoverse.com</code>），省去逐个补域名；下载 CDN 单独列为「下载更新」并固定直连。版本检测按平台归属分：星穹铁道的 hyp-connect 接口走代理，鸣潮的 <code>aki-config-*</code> 索引走直连。</li>
      <li>域名会随游戏版本变化，可展开「域名列表」自行增删；命中情况在「流量监视」的规则列显示为 <code>game:游戏:功能</code>。</li>
      <li>没有配置上游代理时勾选不会生效，请求会自动回退为直连。</li>
     </ul>
    </div>
   </section>

   <section class="page" id="page-settings">
    <div class="panel">
     <h3>代理设置</h3>
     <div class="field"><label>上游代理</label>
      <label class="check"><input type="checkbox" id="f-upstream-on"> 启用上游代理</label>
      <div class="seg" id="upstreamFields">
       <select id="f-proto" style="width:150px"><option value="http">http</option><option value="https">https</option><option value="socks5">socks5</option><option value="socks5h">socks5h</option></select>
       <input id="f-host" placeholder="IP 或域名" style="flex:1">
       <input id="f-port" type="number" min="1" max="65535" placeholder="端口" style="width:120px">
      </div>
      <div class="hint">不勾选则全部直连；只影响判定为网页的流量，下载域名始终直连。</div>
     </div>
     <div class="field"><label>监听模式</label><select id="f-mode"><option value="auto">auto（默认，仅必要时解密）</option><option value="tunnel">tunnel（只记录域名）</option><option value="mitm">mitm（可看完整 URL，需装 CA）</option></select></div>
     <div class="field"><label>未知域名默认走向</label><select id="f-default"><option value="direct">direct（推荐，保证下载直连）</option><option value="proxy">proxy（走代理）</option><option value="block">block（拦截）</option></select></div>
     <div class="field"><label>启动与托盘</label>
      <label class="check"><input type="checkbox" id="f-autostart"> 开机自动启动（静默运行在托盘）</label>
      <label class="check"><input type="checkbox" id="f-tray"> 启用系统托盘图标</label>
     </div>
     <div class="field"><label>关闭 GUI 窗口后</label><select id="f-close"><option value="exit">关闭并退出程序</option><option value="tray">最小化到托盘，程序继续运行</option></select>
      <div class="hint">关闭窗口时按此选项执行；顶栏「退出」始终完全退出。</div>
     </div>
     <div class="field"><label>本地代理监听</label><input id="f-listen" readonly><div class="hint">Steam 系统代理填写此地址，修改需重启程序。</div></div>
     <button class="btn primary" id="btnSaveSettings">保存并应用</button>
    </div>
   </section>

   <section class="page" id="page-rules">
    <div class="panel">
     <h3>路由规则</h3>
     <p>按顺序匹配，第一条命中即生效。改动会立即生效并写入 config.json。</p>
     <textarea id="f-rules" spellcheck="false"></textarea>
     <h3 style="margin-top:18px">绕过列表（逗号分隔）</h3>
     <textarea id="f-bypass" spellcheck="false" style="min-height:110px"></textarea>
     <button class="btn primary" id="btnSaveRules" style="margin-top:14px">保存规则</button>
    </div>
   </section>

   <section class="page" id="page-about">
    <div class="panel about-hero">
     <img class="hero-icon" src="/icon.png" alt="Steam Boost Chain">
     <div>
      <div class="hero-title">Steam Boost Chain</div>
      <div class="hero-sub">版本 v{{VERSION}} · 让 Steam 网页走代理，游戏下载走直连</div>
     </div>
    </div>
    <div class="panel">
     <h3>这个程序做什么</h3>
     <p>本地 HTTP 代理 + 启动器：把 Steam 客户端的网页与登录流量交给上游代理，把游戏下载与 CDN 流量强制直连，两边互不打扰。跨平台，Windows 与 SteamOS 共用同一套核心。</p>
     <div class="meta">
      <div><span>版本</span><b>v{{VERSION}}</b></div>
      <div><span>运行平台</span><b id="a-platform">—</b></div>
      <div><span>本地代理监听</span><b id="a-listen">—</b></div>
      <div><span>已运行</span><b id="a-uptime">—</b></div>
     </div>
    </div>
    <div class="panel">
     <h3>顺手推荐</h3>
     <div class="rec">
      <div class="rec-head">SteamPatchLibrary <span class="tag direct">同作者</span></div>
      <p>自动下载并安装 Steam 游戏补丁的桌面管理器：按 APPID 读取独立配置，支持压缩包直装与安装包引导两种补丁形式，免费无广告。</p>
      <a class="btn" href="https://gitlab.com/wknet1988/steampatchlibrary" target="_blank" rel="noopener noreferrer">访问 GitLab 仓库 ↗</a>
     </div>
    </div>
    <div class="panel">
     <h3>赞助支持</h3>
     <p>本软件完全免费，所有功能都可以直接使用。如果它帮你省了事，欢迎赞助一杯咖啡，支持后续的开发与维护。</p>
     <div class="qrs">
      <figure><img src="/sponsor/alipay.png" alt="支付宝收款码"><figcaption>支付宝</figcaption></figure>
      <figure><img src="/sponsor/wechat.png" alt="微信收款码"><figcaption>微信支付</figcaption></figure>
     </div>
     <div class="row">
      <span class="dim">打开对应 App 的扫一扫即可</span>
      <a class="btn" href="https://www.paypal.me/wknet1988" target="_blank" rel="noopener noreferrer">海外可用 PayPal ↗</a>
     </div>
    </div>
    <div class="about-foot">© 2026 Grandisoft<br>Steam Boost Chain 与 Valve 公司无关，未获 Valve 授权或认可。</div>
   </section>
  </div>
 </div>
</div>
<div class="toast" id="toast"></div>
<script>
const $=id=>document.getElementById(id);
let cfg={},filter='all',busy=false,lastEvents=[];
function toast(msg,err){const t=$('toast');t.textContent=msg;t.className='toast show'+(err?' err':'');setTimeout(()=>t.className='toast',2600)}
function fmt(n){if(n<1024)return n+'B';if(n<1048576)return (n/1024).toFixed(1)+'K';return (n/1048576).toFixed(1)+'M'}
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function show(page){document.querySelectorAll('.page').forEach(p=>p.classList.toggle('on',p.id==='page-'+page));document.querySelectorAll('.nav button').forEach(b=>b.classList.toggle('on',b.dataset.page===page));$('title').textContent={overview:'总览',traffic:'流量监视',games:'游戏加速',settings:'代理设置',rules:'规则管理',about:'关于'}[page];if(page==='rules')loadConfig();if(page==='games')renderGames();if(page==='about'){loadState();loadAbout()}}
document.querySelectorAll('.nav button').forEach(b=>b.onclick=()=>show(b.dataset.page));
$('qSettings').onclick=()=>show('settings');$('qTraffic').onclick=()=>show('traffic');
async function api(path,opt){const r=await fetch(path,opt);return r.json()}
async function loadState(){try{const d=await api('/api/state');const stale=d.steamRunning&&!d.steamLaunched;$('steamState').textContent=d.steamRunning?(stale?'Steam 已在运行（旧实例）':'Steam 运行中'):'Steam 未运行';$('btnSteam').textContent=stale?'刷新网页进程应用代理':(d.steamRunning?'停止 Steam':'启动 Steam');$('btnSteam').className=stale?'btn primary':'btn';const w=$('staleWarn');if(w)w.style.display=stale?'block':'none';const mins=Math.floor(d.uptime/60000);$('uptime').textContent='运行 '+mins+' 分';if($('a-listen'))$('a-listen').textContent=d.guiListen||'—';if($('a-uptime'))$('a-uptime').textContent=mins+' 分钟';}catch(e){}}
function loadAbout(){const ua=navigator.userAgent;const p=/Windows/i.test(ua)?'Windows':/Linux/i.test(ua)?'Linux / SteamOS':/Mac/i.test(ua)?'macOS':'未知';$('a-platform').textContent=p}
async function loadCore(){try{const d=await api('/core/api/events');const s=d.stats;$('s-total').textContent=s.total;$('s-proxy').textContent=s.proxied;$('s-direct').textContent=s.direct;$('s-block').textContent=s.blocked;$('s-bytes').textContent=fmt(s.bytesDown)+' / '+fmt(s.bytesUp);$('localAddr').textContent=d.config.listen;$('upstreamNode').textContent=d.config.upstream||'直连';lastEvents=d.events||[];applyGameHits();const ev=d.events.filter(e=>filter==='all'||e.action===filter);$('rows').innerHTML=ev.length?ev.map(e=>'<tr><td class="dim">'+esc(e.time)+'</td><td><span class="tag '+e.action+'">'+e.action.toUpperCase()+'</span></td><td><b>'+esc(e.host)+'</b><span class="dim">:'+e.port+'</span></td><td><span class="dim">'+esc(e.method)+'</span> <span class="path" title="'+esc(e.path)+'">'+esc(e.path)+'</span></td><td>'+esc(e.status)+'</td><td>↓'+fmt(e.bytesDown)+' ↑'+fmt(e.bytesUp)+'</td><td class="dim">'+e.durationMs+'ms</td><td class="rule">'+esc(e.rule)+'</td><td class="dim">'+esc(e.mode)+'</td></tr>').join(''):'<tr><td colspan="9" class="dim" style="padding:28px;text-align:center">暂无匹配记录</td></tr>';}catch(e){}}
function syncUpstreamFields(){const on=$('f-upstream-on').checked;['f-proto','f-host','f-port'].forEach(id=>$(id).disabled=!on);$('upstreamFields').style.opacity=on?'1':'.45'}
async function loadConfig(){try{const d=await api('/api/config');cfg=d.config||{};$('f-upstream-on').checked=!!cfg.upstream;$('f-proto').value=cfg.proxyProtocol||'socks5';$('f-host').value=cfg.proxyHost||'127.0.0.1';$('f-port').value=cfg.proxyPort||61080;syncUpstreamFields();$('f-mode').value=cfg.mode||'auto';$('f-default').value=cfg.defaultAction||'direct';$('f-autostart').checked=!!(cfg.autostartEffective!==undefined?cfg.autostartEffective:cfg.autostart);$('f-tray').checked=!!cfg.minimizeToTray;$('f-close').value=cfg.closeAction||'exit';$('f-listen').value=cfg.listen||'';if(!$('f-rules').value)$('f-rules').value=JSON.stringify(cfg.rules||[],null,2);if(!$('f-bypass').value)$('f-bypass').value=(cfg.bypass||[]).join(',');if($('page-games').classList.contains('on'))renderGames();}catch(e){}}
async function putConfig(patch){return api('/api/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(patch)})}
function applyGameHits(){document.querySelectorAll('[data-hits]').forEach(el=>{const r='game:'+el.getAttribute('data-hits');el.textContent=lastEvents.filter(e=>e.rule===r).length})}
function renderGames(){const list=$('gameList');const games=cfg.games||[];$('gamesHint').textContent=cfg.upstream?('当前上游代理：'+cfg.upstream+'；登录前请求走代理，下载更新直连'):'尚未配置上游代理，勾选后请求会自动回退为直连';if(!games.length){list.innerHTML='<div class="panel"><p>配置里没有游戏加速条目。</p></div>';return}
list.innerHTML=games.map(g=>{const fs=g.features||[];const total=fs.reduce((n,f)=>n+((f.hosts||[]).length),0);const feats=fs.map(f=>{const hits='<span class="hosts">'+(f.hosts||[]).length+' 条域名规则 · 命中 <b data-hits="'+esc(g.id)+':'+esc(f.id)+'">0</b> 次</span>';if(f.action==='direct'){return '<div class="feat lock"><span class="lock-label">'+esc(f.name)+'</span><span class="chip">直连 · 始终生效</span>'+hits+'</div>'}return '<div class="feat'+(f.enabled?' on':'')+'"><label><input type="checkbox" data-feat="'+esc(g.id)+':'+esc(f.id)+'"'+(f.enabled?' checked':'')+'> '+esc(f.name)+'</label>'+hits+'</div>'}).join('');const areas=fs.map(f=>'<label>'+esc(f.name)+' 域名（每行一个，支持 *.example.com）</label><textarea data-hosts="'+esc(g.id)+':'+esc(f.id)+'" spellcheck="false">'+esc((f.hosts||[]).join('\n'))+'</textarea>').join('');return '<div class="panel game" data-gamecard="'+esc(g.id)+'"><div class="game-head"><span class="game-name">'+esc(g.name)+'</span><span class="badge">'+esc(g.id)+'</span></div>'+(g.note?'<p>'+esc(g.note)+'</p>':'')+feats+'<details class="domains"><summary>域名列表（'+total+'）</summary>'+areas+'</details><div class="row" style="margin-top:12px"><button class="btn primary" data-savegame="'+esc(g.id)+'">保存</button><span class="dim" style="font-size:11px">勾选与域名改动都需保存</span></div></div>'}).join('');
list.querySelectorAll('[data-savegame]').forEach(b=>b.onclick=()=>saveGame(b.getAttribute('data-savegame')));applyGameHits()}
async function saveGame(gid){const card=document.querySelector('[data-gamecard="'+gid+'"]');if(!card)return;const games=JSON.parse(JSON.stringify(cfg.games||[]));const g=games.filter(x=>x.id===gid)[0];if(!g)return;g.features=(g.features||[]).map(f=>{const cb=card.querySelector('input[data-feat="'+gid+':'+f.id+'"]');const ta=card.querySelector('textarea[data-hosts="'+gid+':'+f.id+'"]');return {id:f.id,name:f.name,action:f.action||'proxy',enabled:cb?cb.checked:!!f.enabled,hosts:ta?ta.value.split(/[\s,]+/).map(s=>s.trim()).filter(Boolean):(f.hosts||[])}});const d=await putConfig({games:games});if(d.ok){if(d.config)cfg=d.config;const on=g.features.filter(f=>f.enabled).map(f=>f.name);toast(on.length?('已生效：'+on.join('、')):'已关闭该游戏加速')}else{toast('失败：'+d.error,true)}renderGames()}
$('f-upstream-on').onchange=syncUpstreamFields;
$('btnSaveSettings').onclick=async()=>{const on=$('f-upstream-on').checked;const patch={mode:$('f-mode').value,defaultAction:$('f-default').value,autostart:$('f-autostart').checked,minimizeToTray:$('f-tray').checked,closeAction:$('f-close').value};if(!on){patch.proxyProtocol='socks5';patch.proxyHost='';patch.proxyPort=0}else{patch.proxyProtocol=$('f-proto').value;patch.proxyHost=$('f-host').value.trim();patch.proxyPort=parseInt($('f-port').value,10)||0}const d=await putConfig(patch);toast(d.ok?'设置已保存并生效':'失败：'+d.error,!d.ok);loadCore();loadConfig()};
$('btnSaveRules').onclick=async()=>{let rules,bypass;try{rules=JSON.parse($('f-rules').value);bypass=$('f-bypass').value.split(',').map(s=>s.trim()).filter(Boolean)}catch(e){toast('JSON 格式错误：'+e.message,true);return}const d=await putConfig({rules:rules,bypass:bypass});toast(d.ok?'规则已保存并生效':'失败：'+d.error,!d.ok);$('f-rules').value='';$('f-bypass').value='';loadConfig()};
$('btnSteam').onclick=$('qSteam').onclick=()=>{const t=$('steamState').textContent;if(t.includes('旧实例'))return steam('refresh-web');steam(t.includes('运行中')?'stop':'start')};
$('btnRefreshWeb').onclick=()=>steam('refresh-web');
$('btnRestartSteam').onclick=()=>steam('restart');
async function steam(action){const d=await api('/api/steam',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});const msg=action==='restart'?'Steam 已重启，代理已生效':action==='refresh-web'?('网页进程已刷新'+(d.killed?'（重启 '+d.killed+' 个进程）':'')):action==='start'?'Steam 已启动':'Steam 已停止';toast(d.ok?(d.note||msg):'失败：'+d.error,!d.ok);setTimeout(loadState,1200)}
$('btnTray').onclick=async()=>{if(await appAction('hide')){toast('已最小化到托盘，双击托盘图标可重新打开');setTimeout(()=>window.close(),250)}};
$('btnQuit').onclick=async()=>{if(!confirm('退出后系统代理会恢复原设置，确定退出？'))return;if(await appAction('quit')){bye('程序已退出，系统代理已恢复。可以关闭此窗口。')}};
$('btnClose').onclick=async()=>{const action=(cfg.closeAction||'exit')==='tray'?'hide':'quit';if(!await appAction(action))return;if(action==='hide'){toast('已最小化到托盘');setTimeout(()=>window.close(),250)}else{bye('程序已退出，系统代理已恢复。可以关闭此窗口。')}};
async function appAction(action){try{const r=await fetch('/api/app',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});const d=await r.json();if(!d.ok){toast('操作失败：'+(d.error||'未知错误'),true);return false}return true}catch(e){toast('无法连接到 Steam Boost Chain 服务：'+e.message,true);return false}}
function bye(msg){document.querySelector('.content').innerHTML='<div class="panel" style="text-align:center;padding:60px 20px"><div style="font-size:32px;margin-bottom:16px">◆</div><h3>'+msg+'</h3></div>';window.close()}
document.querySelectorAll('[data-f]').forEach(b=>b.onclick=()=>{filter=b.dataset.f;document.querySelectorAll('[data-f]').forEach(x=>x.classList.toggle('primary',x===b));loadCore()});
// Deep link: /#about opens the about page directly (handy for docs/support links).
const pages=['overview','traffic','games','settings','rules','about'];if(pages.includes(location.hash.slice(1)))show(location.hash.slice(1));
loadState();loadCore();loadConfig();loadAbout();setInterval(loadCore,1000);setInterval(loadState,3000);
</script></body></html>`

// guiHTML is the page actually served: the template with the build version.
var guiHTML = strings.ReplaceAll(guiHTMLTmpl, "{{VERSION}}", versionString())
