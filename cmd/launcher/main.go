package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"steamboostchain/internal/core"
)

// Silent by default: everything goes to logs/launcher.log. -verbose also
// mirrors output to stdout for troubleshooting.
var (
	logMu         sync.Mutex
	logSink       io.Writer = io.Discard
	logFileHandle *os.File
	verboseLogs   bool
)

func initLog(dir string, verbose bool) {
	verboseLogs = verbose
	if err := os.MkdirAll(filepath.Join(dir, "logs"), 0o755); err == nil {
		if f, err := os.OpenFile(filepath.Join(dir, "logs", "launcher.log"),
			os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644); err == nil {
			logFileHandle = f
			logSink = f
		}
	}
	if verbose {
		logSink = io.MultiWriter(logSink, os.Stdout)
	}
}

func pln(a ...interface{}) {
	logMu.Lock()
	defer logMu.Unlock()
	fmt.Fprintln(logSink, a...)
}

func pprintf(format string, a ...interface{}) {
	logMu.Lock()
	defer logMu.Unlock()
	fmt.Fprintf(logSink, format, a...)
}

func main() {
	var opt struct {
		config          string
		core            string
		steam           string
		noSteam         bool
		keepProxy       bool
		dryRun          bool
		installCA       bool
		cli             bool
		skipSystemProxy bool
		verbose         bool
		autostart       bool
	}
	flag.StringVar(&opt.config, "config", "", "path to config.json")
	flag.StringVar(&opt.core, "core", "", "path to the steam-boost-chain-core core binary")
	flag.StringVar(&opt.steam, "steam", "", "path to Steam client (auto-detected by default)")
	flag.BoolVar(&opt.noSteam, "no-steam", false, "only start the proxy, do not launch Steam")
	flag.BoolVar(&opt.keepProxy, "keep-proxy", false, "do not restore system proxy settings on exit")
	flag.BoolVar(&opt.dryRun, "dry-run", false, "print the plan and exit")
	flag.BoolVar(&opt.installCA, "install-ca", false, "install local CA into the user trust store (MITM mode)")
	flag.BoolVar(&opt.cli, "cli", false, "run without the graphical interface")
	flag.BoolVar(&opt.skipSystemProxy, "no-system-proxy", false, "do not modify system proxy settings")
	flag.BoolVar(&opt.verbose, "verbose", false, "also print logs to stdout")
	flag.BoolVar(&opt.autostart, "autostart", false, "started by OS at boot: stay silent in tray")
	flag.Parse()

	cfg, err := core.LoadConfig(opt.config)
	if err != nil {
		fmt.Fprintln(os.Stderr, "配置错误:", err)
		os.Exit(1)
	}
	initLog(cfg.BaseDir, opt.verbose)
	if logFileHandle != nil {
		defer logFileHandle.Close()
	}

	exeDir := filepath.Dir(mustExecutable())
	corePath := opt.core
	if corePath == "" {
		name := "steam-boost-chain-core"
		if runtime.GOOS == "windows" {
			name += ".exe"
		}
		corePath = filepath.Join(exeDir, name)
	}

	guiMode := !opt.cli
	pln("Steam Boost Chain 启动器启动")
	if guiMode {
		pprintf("  GUI 地址   http://%s/\n", cfg.GuiListen)
	}
	pprintf("  配置文件   %s\n", cfg.ConfigPath)
	pprintf("  核心程序   %s\n", corePath)
	pprintf("  代理监听   %s\n", cfg.Listen)
	pprintf("  上游代理   %s\n", valueOr(cfg.UpstreamURL(), "直连"))
	pln("  下载/CDN   DIRECT（不经过代理）")
	pprintf("  绕过列表   %s\n", cfg.NoProxyList())

	if opt.dryRun {
		pln("  --dry-run：仅显示配置，未做任何更改")
		return
	}
	if _, err := os.Stat(corePath); err != nil {
		pln("  找不到核心程序:", corePath)
		os.Exit(1)
	}

	state := newAppState(cfg)
	state.mu.Lock()
	state.steamOverride = opt.steam
	state.mu.Unlock()

	coreCmd := exec.Command(corePath, "-config", cfg.ConfigPath)
	if logFileHandle != nil {
		coreCmd.Stdout = logFileHandle
		coreCmd.Stderr = logFileHandle
	} else {
		coreCmd.Stdout = io.Discard
		coreCmd.Stderr = io.Discard
	}
	prepareCmd(coreCmd)
	if err := coreCmd.Start(); err != nil {
		pln("  启动核心失败:", err)
		os.Exit(1)
	}
	coreDone := make(chan error, 1)
	go func() { coreDone <- coreCmd.Wait() }()

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	if err := core.WaitHealthy(ctx, cfg.ControlListen); err != nil {
		cancel()
		pln("  核心未就绪:", err)
		coreCmd.Process.Kill()
		os.Exit(1)
	}
	cancel()

	if opt.installCA {
		if err := installCA(core.CertPath(cfg)); err != nil {
			pln("  CA 安装提示:", err)
		} else {
			pln("  本地 CA 已安装到当前用户信任库")
		}
	}

	if opt.skipSystemProxy {
		pln("  已跳过系统代理设置（--no-system-proxy）")
	} else if err := configureProxy(cfg); err != nil {
		pln("  警告：系统代理配置失败:", err)
		pln("        Steam 仍会通过环境变量使用本地代理。")
	} else {
		pln("  系统代理已配置（退出时自动恢复）")
	}
	state.mu.Lock()
	state.proxyConfigured = !opt.skipSystemProxy
	state.mu.Unlock()

	var cleanupOnce sync.Once
	cleanup := func() {
		cleanupOnce.Do(func() {
			_ = state.stopSteam()
			if !opt.keepProxy && !opt.skipSystemProxy {
				if err := restoreProxy(cfg); err != nil {
					pln("  恢复系统代理失败:", err)
				} else {
					pln("  系统代理已恢复")
				}
			}
			if coreCmd.Process != nil {
				_ = coreCmd.Process.Kill()
			}
			pln("  已退出")
		})
	}
	defer cleanup()

	if guiMode {
		if err := startGUIServer(state); err != nil {
			pln("  GUI 启动失败，回退到命令行模式:", err)
			guiMode = false
		} else {
			pprintf("  GUI 已就绪：http://%s/\n", cfg.GuiListen)
			if cfg.MinimizeToTray || cfg.CloseAction == "tray" {
				go startTray(state)
			}
			if !opt.autostart {
				openGUIWindow(guiURL(cfg))
			}
		}
	}

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	steamCh := state.steamDone

	if opt.autostart {
		pln("  开机自启模式：常驻托盘，未自动打开窗口或 Steam")
	} else if opt.noSteam {
		pln("  未启动 Steam（--no-steam）")
	} else if isSteamRunning() {
		// Launching steam.exe against an existing instance only activates it;
		// the old steamwebhelper keeps the stale proxy settings. Leave it to
		// the GUI's explicit "restart" action instead of silently failing.
		pln("  检测到 Steam 已在运行：不会自动激活旧实例。请在 GUI 中点击「重启 Steam 应用代理」以让代理生效。")
	} else if path, err := state.startSteam(); err != nil {
		pln("  未启动 Steam:", err)
	} else {
		pprintf("  已启动 Steam   %s\n", path)
	}

	for {
		select {
		case err := <-coreDone:
			pln("  核心代理已退出:", err)
			return
		case err := <-steamCh:
			pln("  Steam 已退出:", err)
			if !guiMode {
				return
			}
			steamCh = nil
		case s := <-sigCh:
			pln("  收到信号:", s)
			return
		case <-state.quit:
			pln("  用户请求退出")
			return
		}
	}
}

func valueOr(s, fallback string) string {
	if strings.TrimSpace(s) == "" {
		return fallback
	}
	return s
}

func mustExecutable() string {
	p, err := os.Executable()
	if err != nil {
		return "."
	}
	return p
}

// steamEnv gives the Steam process explicit proxy variables plus a NO_PROXY
// list that keeps game downloads and CDN traffic completely direct.
func steamEnv(cfg *core.Config) []string {
	env := make([]string, 0, len(os.Environ())+6)
	for _, e := range os.Environ() {
		key := strings.SplitN(e, "=", 2)[0]
		switch strings.ToLower(key) {
		case "http_proxy", "https_proxy", "all_proxy", "no_proxy":
			continue
		}
		env = append(env, e)
	}
	proxy := "http://" + cfg.Listen
	noProxy := cfg.NoProxyList()
	env = append(env,
		"HTTP_PROXY="+proxy, "http_proxy="+proxy,
		"HTTPS_PROXY="+proxy, "https_proxy="+proxy,
		"ALL_PROXY="+proxy, "all_proxy="+proxy,
		"NO_PROXY="+noProxy, "no_proxy="+noProxy,
	)
	return env
}
