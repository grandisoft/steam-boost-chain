package main

import (
	"context"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"steamboostchain/internal/core"
)

// 主版本号固定 1.0.0，开发期靠「通道 + 序号」区分每次出包；channel 与
// buildSerial 由 build.sh 通过 -ldflags -X 注入，和 Windows 界面读的
// app/sbs/paths.py 是同一个版本串。
const version = "1.0.0"

var (
	channel     = "alpha"
	buildSerial = ""
)

func versionString() string {
	if buildSerial == "" {
		return version
	}
	return version + "-" + channel + "-" + buildSerial
}

func main() {
	configPath := flag.String("config", "", "path to config.json (default: next to executable)")
	showVersion := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Println("Steam Boost Chain core", versionString())
		return
	}

	cfg, err := core.LoadConfig(*configPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, "config error:", err)
		os.Exit(1)
	}

	store := core.NewStore(cfg)
	proxy := core.NewProxy(cfg, store)
	if err := proxy.Start(); err != nil {
		fmt.Fprintln(os.Stderr, "start error:", err)
		os.Exit(1)
	}

	// 热点开不起来（没网卡、没驱动）不该拦住核心：照常服务 Steam 代理即可。
	if err := proxy.AutoStartHotspot(); err != nil {
		fmt.Fprintln(os.Stderr, "hotspot:", err)
	}

	up := cfg.UpstreamURL()
	if up == "" {
		up = "(未设置 · 全部直连)"
	}
	fmt.Printf("Steam Boost Chain %s 已启动\n", versionString())
	fmt.Printf("  代理监听   http://%s   (在 Steam 的系统/环境代理中填写此地址)\n", cfg.Listen)
	fmt.Printf("  监控面板   http://%s/\n", cfg.ControlListen)
	fmt.Printf("  上游代理   %s\n", up)
	fmt.Printf("  默认走向   %s（下载/CDN 强制直连）\n", cfg.DefaultAction)
	fmt.Printf("  访问日志   %s\n", cfg.LogDir)
	fmt.Println("按 Ctrl+C 停止")

	ch := make(chan os.Signal, 1)
	signal.Notify(ch, os.Interrupt, syscall.SIGTERM)
	<-ch
	fmt.Println("\n正在停止…")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	proxy.Shutdown(ctx)
	http.DefaultClient.CloseIdleConnections()
}
