//go:build !windows

package core

import (
	"errors"
)

// 非 Windows 平台没有 ICS 热点，也没有 WinDivert，热点引擎不提供。保留可编译
// 的退化实现，让 SteamOS 版的核心仍能启动，界面据 Supported=false 给出提示。
type unsupportedBackend struct{}

var errHotspotUnsupported = errors.New(
	"链式热点目前只支持 Windows：靠系统「移动热点」提供信道，再借 WinDivert 做用户态 NAT；" +
		"SteamOS 上的热点请直接用 nftables TPROXY")

func newHotspotBackend(string) hotspotBackend { return unsupportedBackend{} }

func (unsupportedBackend) Supported() bool { return false }

func (unsupportedBackend) SystemActive() (hotspotNetInfo, bool) {
	return hotspotNetInfo{}, false
}

func (unsupportedBackend) Attach(*natTable, hotspotNetInfo, int) (redirector, error) {
	return nil, errHotspotUnsupported
}
