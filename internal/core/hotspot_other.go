//go:build !windows

package core

import (
	"errors"
	"net"
)

// 非 Windows 平台没有 WinDivert，热点引擎不提供。保留可编译的退化实现，
// 让 SteamOS 版的核心仍能启动，界面据 Supported=false 给出提示。
type unsupportedBackend struct{}

var errHotspotUnsupported = errors.New(
	"链式热点目前只支持 Windows（需要 WinDivert 做用户态 NAT）；SteamOS 上的热点请直接用 nftables TPROXY")

func newHotspotBackend(string) hotspotBackend { return unsupportedBackend{} }

func (unsupportedBackend) Prepare(string) (hotspotNetInfo, error) {
	return hotspotNetInfo{}, errHotspotUnsupported
}
func (unsupportedBackend) Enable(string, string) error { return errHotspotUnsupported }
func (unsupportedBackend) Disable() error              { return nil }
func (unsupportedBackend) Gateway() (net.IP, error)    { return nil, errHotspotUnsupported }
func (unsupportedBackend) StartRedirect(*natTable, net.IP, int) (redirector, error) {
	return nil, errHotspotUnsupported
}
