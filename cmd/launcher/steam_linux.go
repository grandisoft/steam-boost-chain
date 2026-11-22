//go:build linux

package main

import (
	"os"
	"strconv"
	"strings"
	"syscall"
)

// steamProcessPIDs finds Steam client processes by scanning /proc.
// It matches steam and steamwebhelper (SteamOS native / Proton helper).
func steamProcessPIDs() []uint32 {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil
	}
	pids := []uint32{}
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		pid, err := strconv.ParseUint(e.Name(), 10, 32)
		if err != nil {
			continue
		}
		cmdline, err := os.ReadFile("/proc/" + e.Name() + "/cmdline")
		if err != nil {
			continue
		}
		name := strings.ToLower(strings.ReplaceAll(string(cmdline), "\x00", " "))
		if strings.Contains(name, "steamwebhelper") || strings.Contains(name, "/steam") || strings.Contains(name, "steam.sh") {
			pids = append(pids, uint32(pid))
		}
	}
	return pids
}

func isSteamRunning() bool {
	return len(steamProcessPIDs()) > 0
}

func steamWebHelperPIDs() []uint32 {
	all := steamProcessPIDs()
	pids := []uint32{}
	for _, pid := range all {
		cmdline, err := os.ReadFile("/proc/" + strconv.FormatUint(uint64(pid), 10) + "/cmdline")
		if err != nil {
			continue
		}
		if strings.Contains(strings.ToLower(strings.ReplaceAll(string(cmdline), "\x00", " ")), "steamwebhelper") {
			pids = append(pids, pid)
		}
	}
	return pids
}

func terminatePIDs(pids []uint32) int {
	killed := 0
	for _, pid := range pids {
		if err := syscall.Kill(int(pid), syscall.SIGKILL); err == nil {
			killed++
		}
	}
	return killed
}

func killSteamProcesses() int {
	return terminatePIDs(steamProcessPIDs())
}

func killSteamWebHelpers() int {
	return terminatePIDs(steamWebHelperPIDs())
}
