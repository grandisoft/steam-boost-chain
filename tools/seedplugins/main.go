// 构建辅助：把内置插件写进发行包的 plugins/ 目录。
//
// 程序首次运行时也会在配置目录旁边自动播种（见 core.SeedPlugins），
// 这里只是让压缩包解压出来就有样板文件可抄，用户不用先跑一次程序。
package main

import (
	"fmt"
	"os"

	"steamboostchain/internal/core"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: seedplugins <dir>")
		os.Exit(2)
	}
	base := os.Args[1]
	plugins := core.DefaultPlugins()
	// 走一遍规范化，保证写出的文件与运行时加载的形态一致（kind / 默认名字等）
	if err := core.SeedPlugins(base, plugins); err != nil {
		fmt.Fprintf(os.Stderr, "seedplugins: %v\n", err)
		os.Exit(1)
	}
	fmt.Printf("plugins seeded: %s\n", core.PluginsDir(base))
}
