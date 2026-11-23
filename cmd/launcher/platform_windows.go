//go:build windows

package main

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unsafe"

	"steamboostchain/internal/core"
)

const (
	ieSettings = `HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings`
	runKey     = `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
	runName    = "Steam Boost Chain"
)

// Registry access uses advapi32 directly: no reg.exe process, no console flash.
var (
	advapi32        = syscall.NewLazyDLL("advapi32.dll")
	procCreateKey   = advapi32.NewProc("RegCreateKeyExW")
	procOpenKey     = advapi32.NewProc("RegOpenKeyExW")
	procQueryValue  = advapi32.NewProc("RegQueryValueExW")
	procSetValue    = advapi32.NewProc("RegSetValueExW")
	procDeleteValue = advapi32.NewProc("RegDeleteValueW")
)

const (
	regSZ    = 1
	regDword = 4
	keyWrite = 0x20006
	keyRead  = 0x20019
	hklm     = 0x80000002
)

type regData struct {
	typ   uint32
	str   string
	dword uint32
}

// regSubKey strips the textual hive prefix. RegOpenKeyEx/RegCreateKeyEx
// already receive the root HKEY as their first argument, so passing a path
// like "HKCU\Software\..." would create/read "HKCU\HKCU\Software\..." instead.
func regSubKey(path string) string {
	p := strings.ReplaceAll(path, "/", `\`)
	upper := strings.ToUpper(p)
	for _, prefix := range []string{`HKEY_CURRENT_USER\`, `HKCU\`, `HKEY_LOCAL_MACHINE\`, `HKLM\`} {
		if strings.HasPrefix(upper, prefix) {
			return p[len(prefix):]
		}
	}
	return p
}

func openRegKey(path string, write bool) (syscall.Handle, error) {
	p, err := syscall.UTF16PtrFromString(regSubKey(path))
	if err != nil {
		return 0, err
	}
	var h syscall.Handle
	var ret uintptr
	if write {
		ret, _, _ = procCreateKey.Call(uintptr(syscall.HKEY_CURRENT_USER), uintptr(unsafe.Pointer(p)), 0, 0, 0, uintptr(keyWrite), 0, uintptr(unsafe.Pointer(&h)), 0)
	} else {
		ret, _, _ = procOpenKey.Call(uintptr(syscall.HKEY_CURRENT_USER), uintptr(unsafe.Pointer(p)), 0, uintptr(keyRead), uintptr(unsafe.Pointer(&h)))
	}
	if ret != 0 {
		return 0, fmt.Errorf("registry key %s: error %d", path, ret)
	}
	return h, nil
}

func regRead(path, name string) (regData, bool) {
	return regReadEx(uintptr(syscall.HKEY_CURRENT_USER), path, name)
}

func regReadHKLM(path, name string) (regData, bool) {
	return regReadEx(hklm, path, name)
}

func regReadEx(root uintptr, path, name string) (regData, bool) {
	p, err := syscall.UTF16PtrFromString(regSubKey(path))
	if err != nil {
		return regData{}, false
	}
	var h syscall.Handle
	ret, _, _ := procOpenKey.Call(root, uintptr(unsafe.Pointer(p)), 0, uintptr(keyRead), uintptr(unsafe.Pointer(&h)))
	if ret != 0 {
		return regData{}, false
	}
	defer syscall.RegCloseKey(h)
	return regReadHandle(h, name)
}

func regReadHandle(h syscall.Handle, name string) (regData, bool) {
	p, _ := syscall.UTF16PtrFromString(name)
	var typ, size uint32
	ret, _, _ := procQueryValue.Call(uintptr(h), uintptr(unsafe.Pointer(p)), 0,
		uintptr(unsafe.Pointer(&typ)), 0, uintptr(unsafe.Pointer(&size)))
	if ret != 0 || size == 0 {
		return regData{}, false
	}
	buf := make([]byte, size)
	ret, _, _ = procQueryValue.Call(uintptr(h), uintptr(unsafe.Pointer(p)), 0,
		uintptr(unsafe.Pointer(&typ)), uintptr(unsafe.Pointer(&buf[0])), uintptr(unsafe.Pointer(&size)))
	if ret != 0 {
		return regData{}, false
	}
	switch typ {
	case regSZ:
		chars := unsafe.Slice((*uint16)(unsafe.Pointer(&buf[0])), len(buf)/2)
		return regData{typ: typ, str: syscall.UTF16ToString(chars)}, true
	case regDword:
		if len(buf) >= 4 {
			return regData{typ: typ, dword: binary.LittleEndian.Uint32(buf)}, true
		}
	}
	return regData{typ: typ}, false
}

func regWriteString(path, name, value string) error {
	h, err := openRegKey(path, true)
	if err != nil {
		return err
	}
	defer syscall.RegCloseKey(h)
	p, _ := syscall.UTF16PtrFromString(name)
	data, _ := syscall.UTF16FromString(value)
	ret, _, _ := procSetValue.Call(uintptr(h), uintptr(unsafe.Pointer(p)), 0, uintptr(regSZ),
		uintptr(unsafe.Pointer(&data[0])), uintptr(len(data)*2))
	if ret != 0 {
		return fmt.Errorf("registry write %s: error %d", name, ret)
	}
	return nil
}

func regWriteDword(path, name string, value uint32) error {
	h, err := openRegKey(path, true)
	if err != nil {
		return err
	}
	defer syscall.RegCloseKey(h)
	p, _ := syscall.UTF16PtrFromString(name)
	buf := make([]byte, 4)
	binary.LittleEndian.PutUint32(buf, value)
	ret, _, _ := procSetValue.Call(uintptr(h), uintptr(unsafe.Pointer(p)), 0, uintptr(regDword),
		uintptr(unsafe.Pointer(&buf[0])), 4)
	if ret != 0 {
		return fmt.Errorf("registry write %s: error %d", name, ret)
	}
	return nil
}

func regDelete(path, name string) error {
	h, err := openRegKey(path, true)
	if err != nil {
		return nil // key itself missing is fine
	}
	defer syscall.RegCloseKey(h)
	p, _ := syscall.UTF16PtrFromString(name)
	ret, _, _ := procDeleteValue.Call(uintptr(h), uintptr(unsafe.Pointer(p)))
	if ret != 0 && ret != 2 { // ERROR_FILE_NOT_FOUND
		return fmt.Errorf("registry delete %s: error %d", name, ret)
	}
	return nil
}

func setAutoStart(enabled bool, exePath string) error {
	if enabled {
		return regWriteString(runKey, runName, `"`+exePath+`" -autostart`)
	}
	return regDelete(runKey, runName)
}

func isAutoStartEnabled(exePath string) bool {
	v, ok := regRead(runKey, runName)
	return ok && strings.Contains(v.str, "Steam Boost Chain")
}

func regQueryValue(path, name string) (string, bool) {
	v, ok := regRead(path, name)
	if !ok {
		return "", false
	}
	if v.typ == regDword {
		return fmt.Sprintf("0x%x", v.dword), true
	}
	return v.str, true
}

type proxyBackup struct {
	Enable      string `json:"enable"`
	Server      string `json:"server"`
	Override    string `json:"override"`
	HasEnable   bool   `json:"hasEnable"`
	HasServer   bool   `json:"hasServer"`
	HasOverride bool   `json:"hasOverride"`
}

var (
	wininet            = syscall.NewLazyDLL("wininet.dll")
	setOption          = wininet.NewProc("InternetSetOptionW")
	procSendMsgTimeout = user32.NewProc("SendMessageTimeoutW")
)

const (
	hwndBroadcast   = 0xffff
	wmSettingChange = 0x001a
	smtoAbortIfHung = 0x0002
)

func refreshWinINET() {
	// INTERNET_OPTION_SETTINGS_CHANGED = 39, INTERNET_OPTION_REFRESH = 37
	setOption.Call(0, 39, 0, 0)
	setOption.Call(0, 37, 0, 0)
	// Chromium/CEF (steamwebhelper) listens for WM_SETTINGCHANGE with
	// "Internet Settings" and re-reads the proxy without a full restart.
	p, err := syscall.UTF16PtrFromString("Internet Settings")
	if err != nil {
		return
	}
	var result uintptr
	procSendMsgTimeout.Call(hwndBroadcast, wmSettingChange, 0,
		uintptr(unsafe.Pointer(p)), smtoAbortIfHung, 2000, uintptr(unsafe.Pointer(&result)))
}

func backupPath(cfg *core.Config) string {
	return filepath.Join(cfg.BaseDir, "proxy-backup-windows.json")
}

func configureProxy(cfg *core.Config) error {
	b := proxyBackup{}
	b.Enable, b.HasEnable = regQuery(ieSettings, "ProxyEnable")
	b.Server, b.HasServer = regQuery(ieSettings, "ProxyServer")
	b.Override, b.HasOverride = regQuery(ieSettings, "ProxyOverride")

	data, _ := json.MarshalIndent(b, "", "  ")
	_ = os.WriteFile(backupPath(cfg), append(data, '\n'), 0o600)

	server := cfg.Listen
	override := "<local>"
	for _, p := range strings.Split(cfg.NoProxyList(), ",") {
		if p != "" {
			override += ";" + p
		}
	}
	if err := regAdd(ieSettings, "ProxyEnable", "1", "REG_DWORD"); err != nil {
		return err
	}
	if err := regAdd(ieSettings, "ProxyServer", server, "REG_SZ"); err != nil {
		return err
	}
	if err := regAdd(ieSettings, "ProxyOverride", override, "REG_SZ"); err != nil {
		return err
	}
	refreshWinINET()
	return nil
}

func restoreProxy(cfg *core.Config) error {
	data, err := os.ReadFile(backupPath(cfg))
	if err != nil {
		return nil // nothing was backed up
	}
	var b proxyBackup
	if err := json.Unmarshal(data, &b); err != nil {
		return err
	}
	restoreValue := func(name, val string, had bool, typ string) {
		if had {
			_ = regAdd(ieSettings, name, val, typ)
		} else {
			_ = regDelete(ieSettings, name)
		}
	}
	restoreValue("ProxyEnable", b.Enable, b.HasEnable, "REG_DWORD")
	restoreValue("ProxyServer", b.Server, b.HasServer, "REG_SZ")
	restoreValue("ProxyOverride", b.Override, b.HasOverride, "REG_SZ")
	refreshWinINET()
	_ = os.Remove(backupPath(cfg))
	return nil
}

func regQuery(path, name string) (string, bool) {
	return regQueryValue(path, name)
}

func regQueryHKLM(path, name string) (string, bool) {
	v, ok := regReadHKLM(path, name)
	if !ok {
		return "", false
	}
	return v.str, true
}

func regAdd(path, name, value, typ string) error {
	if typ == "REG_DWORD" {
		n, err := strconv.ParseUint(strings.TrimPrefix(value, "0x"), 0, 32)
		if err != nil {
			n = 1
		}
		return regWriteDword(path, name, uint32(n))
	}
	return regWriteString(path, name, value)
}

func detectSteam() (string, error) {
	candidates := []string{}
	if v, ok := regQuery(`HKCU\Software\Valve\Steam`, "SteamExe"); ok {
		candidates = append(candidates, strings.Trim(v, `"`))
	}
	if v, ok := regQueryHKLM(`HKLM\SOFTWARE\WOW6432Node\Valve\Steam`, "InstallPath"); ok {
		candidates = append(candidates, filepath.Join(v, "steam.exe"))
	}
	candidates = append(candidates,
		`C:\Program Files (x86)\Steam\steam.exe`,
		`C:\Program Files\Steam\steam.exe`,
	)
	for _, p := range candidates {
		if p != "" {
			if abs, err := filepath.Abs(p); err == nil {
				if _, err := os.Stat(abs); err == nil {
					return abs, nil
				}
			}
		}
	}
	return "", fmt.Errorf("未在注册表或常见路径找到 steam.exe")
}

func prepareCmd(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
}

func installCA(certPath string) error {
	if _, err := os.Stat(certPath); err != nil {
		return fmt.Errorf("未找到 CA 证书 %s（请先以 MITM 模式启动核心）", certPath)
	}
	out, err := exec.Command("certutil", "-addstore", "-user", "Root", certPath).CombinedOutput()
	if err != nil {
		return fmt.Errorf("certutil 失败: %v (%s)", err, strings.TrimSpace(string(out)))
	}
	return nil
}
