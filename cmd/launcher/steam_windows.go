//go:build windows

package main

import (
	"strings"
	"syscall"
	"unsafe"
)

const (
	th32csSnapProc   = 0x00000002
	maxPath          = 260
	processTerminate = 0x0001
)

type processEntry32 struct {
	DwSize              uint32
	CntUsage            uint32
	Th32ProcessID       uint32
	Th32DefaultHeapID   uintptr
	Th32ModuleID        uint32
	CntThreads          uint32
	Th32ParentProcessID uint32
	PcPriClassBase      int32
	DwFlags             uint32
	SzExeFile           [maxPath]uint16
}

var (
	procSnapshot  = kernel32.NewProc("CreateToolhelp32Snapshot")
	procProcFirst = kernel32.NewProc("Process32FirstW")
	procProcNext  = kernel32.NewProc("Process32NextW")
	procOpenProc  = kernel32.NewProc("OpenProcess")
	procTerminate = kernel32.NewProc("TerminateProcess")
)

// steamProcessPIDs returns PIDs of running Steam client processes.
// steamservice.exe runs in session 0 and normally cannot be terminated
// without elevation; stopping steam.exe and its web helpers is sufficient.
func steamProcessPIDs() []uint32 {
	snap, _, _ := procSnapshot.Call(th32csSnapProc, 0)
	if snap == ^uintptr(0) {
		return nil
	}
	defer procCloseHandle.Call(snap)

	var pe processEntry32
	pe.DwSize = uint32(unsafe.Sizeof(pe))
	pids := []uint32{}
	ret, _, _ := procProcFirst.Call(snap, uintptr(unsafe.Pointer(&pe)))
	for ret != 0 {
		name := strings.ToLower(syscall.UTF16ToString(pe.SzExeFile[:]))
		if name == "steam.exe" || name == "steamwebhelper.exe" {
			pids = append(pids, pe.Th32ProcessID)
		}
		pe.DwSize = uint32(unsafe.Sizeof(pe))
		ret, _, _ = procProcNext.Call(snap, uintptr(unsafe.Pointer(&pe)))
	}
	return pids
}

func isSteamRunning() bool {
	return len(steamProcessPIDs()) > 0
}

// steamWebHelperPIDs returns only the CEF web renderer processes. Steam
// relaunches these automatically when they die, so killing just them applies
// new proxy settings without a full Steam restart (no re-login, games stay up).
func steamWebHelperPIDs() []uint32 {
	snap, _, _ := procSnapshot.Call(th32csSnapProc, 0)
	if snap == ^uintptr(0) {
		return nil
	}
	defer procCloseHandle.Call(snap)

	var pe processEntry32
	pe.DwSize = uint32(unsafe.Sizeof(pe))
	pids := []uint32{}
	ret, _, _ := procProcFirst.Call(snap, uintptr(unsafe.Pointer(&pe)))
	for ret != 0 {
		if strings.ToLower(syscall.UTF16ToString(pe.SzExeFile[:])) == "steamwebhelper.exe" {
			pids = append(pids, pe.Th32ProcessID)
		}
		pe.DwSize = uint32(unsafe.Sizeof(pe))
		ret, _, _ = procProcNext.Call(snap, uintptr(unsafe.Pointer(&pe)))
	}
	return pids
}

func terminatePIDs(pids []uint32) int {
	killed := 0
	for _, pid := range pids {
		h, _, _ := procOpenProc.Call(processTerminate, 0, uintptr(pid))
		if h == 0 {
			continue
		}
		if ret, _, _ := procTerminate.Call(h, 1); ret != 0 {
			killed++
		}
		procCloseHandle.Call(h)
	}
	return killed
}

func killSteamProcesses() int {
	return terminatePIDs(steamProcessPIDs())
}

func killSteamWebHelpers() int {
	return terminatePIDs(steamWebHelperPIDs())
}
