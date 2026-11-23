//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"syscall"
	"unsafe"
)

func openGUIWindow(rawurl string) {
	if os.Getenv("STEAMBOOSTER_NO_BROWSER") == "1" {
		return
	}
	exeDir := filepath.Dir(mustExecutable())
	// 16:9 by default. Chromium honours --window-size in app mode.
	appArgs := []string{"--app=" + rawurl, "--window-size=" + guiWindowSize}
	browsers := []struct {
		path string
		args []string
	}{
		{filepath.Join(exeDir, "msedge.exe"), appArgs},
		{filepath.Join(osProgramFiles(), "Microsoft", "Edge", "Application", "msedge.exe"), appArgs},
		{filepath.Join(osProgramFiles86(), "Microsoft", "Edge", "Application", "msedge.exe"), appArgs},
		{filepath.Join(osProgramFiles(), "Google", "Chrome", "Application", "chrome.exe"), appArgs},
		{filepath.Join(osProgramFiles86(), "Google", "Chrome", "Application", "chrome.exe"), appArgs},
	}
	for _, b := range browsers {
		if _, err := syscall.UTF16PtrFromString(b.path); err == nil {
			if fileExists(b.path) {
				cmd := exec.Command(b.path, b.args...)
				if err := cmd.Start(); err == nil {
					return
				}
			}
		}
	}
	// Fall back to the default browser.
	_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", rawurl).Start()
}

func osProgramFiles() string   { return os.Getenv("ProgramFiles") }
func osProgramFiles86() string { return os.Getenv("ProgramFiles(x86)") }
func fileExists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

// ---- system tray ----

const (
	wmUser     = 0x0400
	wmTray     = wmUser + 1
	nimAdd     = 0
	nimModify  = 1
	nimDelete  = 2
	nifMessage = 0x0002
	nifIcon    = 0x0001
	nifTip     = 0x0004
)

type trayGUID struct {
	Data1 uint32
	Data2 uint16
	Data3 uint16
	Data4 [8]byte
}

type notifyIconData struct {
	CbSize          uint32
	Hwnd            syscall.Handle
	UID             uint32
	Flags           uint32
	CallbackMessage uint32
	HIcon           syscall.Handle
	SzTip           [128]uint16
	DwState         uint32
	DwStateMask     uint32
	SzInfo          [256]uint16
	UTimeout        uint32
	SzInfoTitle     [64]uint16
	DwInfoFlags     uint32
	GuidItem        trayGUID
	HBalloonIcon    syscall.Handle
}

type trayWndClass struct {
	CbSize        uint32
	Style         uint32
	LpfnWndProc   uintptr
	CbClsExtra    int32
	CbWndExtra    int32
	HInstance     syscall.Handle
	HIcon         syscall.Handle
	HCursor       syscall.Handle
	HbrBackground syscall.Handle
	LpszMenuName  *uint16
	LpszClassName *uint16
	HIconSm       syscall.Handle
}

type trayMsg struct {
	Hwnd    syscall.Handle
	Message uint32
	WParam  uintptr
	LParam  int
	Time    uint32
	PtX     int32
	PtY     int32
}

var (
	user32   = syscall.NewLazyDLL("user32.dll")
	shell32  = syscall.NewLazyDLL("shell32.dll")
	kernel32 = syscall.NewLazyDLL("kernel32.dll")

	procRegisterClass   = user32.NewProc("RegisterClassExW")
	procCreateWindow    = user32.NewProc("CreateWindowExW")
	procDefWindowProc   = user32.NewProc("DefWindowProcW")
	procGetMessage      = user32.NewProc("GetMessageW")
	procTranslateMsg    = user32.NewProc("TranslateMessage")
	procDispatchMsg     = user32.NewProc("DispatchMessageW")
	procLoadIcon        = user32.NewProc("LoadIconW")
	procLoadImage       = user32.NewProc("LoadImageW")
	procShellNotify     = shell32.NewProc("Shell_NotifyIconW")
	procGetModuleHandle = kernel32.NewProc("GetModuleHandleW")
	procCloseHandle     = kernel32.NewProc("CloseHandle")

	trayOnce  sync.Once
	trayHwnd  syscall.Handle
	trayState *appState
	trayProc  = syscall.NewCallback(trayWndProc)
)

func trayWndProc(hwnd syscall.Handle, msg uint32, wparam, lparam uintptr) uintptr {
	if msg == wmTray {
		low := int32(uint32(lparam) & 0xffff)
		switch low {
		case 0x0203: // WM_LBUTTONDBLCLK
			trayState.mu.RLock()
			u := guiURL(trayState.cfg)
			trayState.mu.RUnlock()
			openGUIWindow(u)
		case 0x0204: // WM_RBUTTONUP
			trayState.mu.RLock()
			u := guiURL(trayState.cfg)
			trayState.mu.RUnlock()
			openGUIWindow(u)
		}
		return 0
	}
	r, _, _ := procDefWindowProc.Call(uintptr(hwnd), uintptr(msg), wparam, lparam)
	return r
}

func startTray(state *appState) {
	trayState = state
	trayOnce.Do(func() {
		defer func() { _ = recover() }()
		hInst, _, _ := procGetModuleHandle.Call(0)
		className, _ := syscall.UTF16PtrFromString("SteamBoostChainTrayClass")
		wc := trayWndClass{
			CbSize:        uint32(unsafe.Sizeof(trayWndClass{})),
			LpfnWndProc:   trayProc,
			HInstance:     syscall.Handle(hInst),
			LpszClassName: className,
		}
		procRegisterClass.Call(uintptr(unsafe.Pointer(&wc)))
		hwnd, _, _ := procCreateWindow.Call(0, uintptr(unsafe.Pointer(className)),
			uintptr(unsafe.Pointer(className)), 0, 0, 0, 0, 0, 0, 0, hInst, 0)
		if hwnd == 0 {
			return
		}
		trayHwnd = syscall.Handle(hwnd)

		// Load our own icon from the exe resource (APP_ICON), scaled to tray size.
		resName, _ := syscall.UTF16PtrFromString("APP_ICON")
		icon, _, _ := procLoadImage.Call(hInst, uintptr(unsafe.Pointer(resName)), 1, /*IMAGE_ICON*/
			16, 16, 0 /*LR_DEFAULTCOLOR*/)
		if icon == 0 {
			icon, _, _ = procLoadIcon.Call(0, 32512) // fallback: IDI_APPLICATION
		}
		nd := notifyIconData{
			CbSize:          uint32(unsafe.Sizeof(notifyIconData{})),
			Hwnd:            trayHwnd,
			UID:             1,
			Flags:           nifMessage | nifIcon | nifTip,
			CallbackMessage: wmTray,
			HIcon:           syscall.Handle(icon),
		}
		copy(nd.SzTip[:], syscall.StringToUTF16("Steam Boost Chain · 双击打开面板"))
		procShellNotify.Call(nimAdd, uintptr(unsafe.Pointer(&nd)))

		var m trayMsg
		for {
			ret, _, _ := procGetMessage.Call(uintptr(unsafe.Pointer(&m)), 0, 0, 0)
			if ret == 0 || ret == ^uintptr(0) {
				break
			}
			procTranslateMsg.Call(uintptr(unsafe.Pointer(&m)))
			procDispatchMsg.Call(uintptr(unsafe.Pointer(&m)))
		}
		procShellNotify.Call(nimDelete, uintptr(unsafe.Pointer(&nd)))
	})
}
