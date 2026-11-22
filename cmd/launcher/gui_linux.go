//go:build linux

package main

import (
	"os"
	"os/exec"
)

func openGUIWindow(rawurl string) {
	if os.Getenv("STEAMBOOSTER_NO_BROWSER") == "1" {
		return
	}
	windowArg := "--window-size=" + guiWindowSize
	candidates := []struct {
		bin  string
		args []string
	}{
		{"google-chrome", []string{"--app=" + rawurl, windowArg}},
		{"google-chrome-stable", []string{"--app=" + rawurl, windowArg}},
		{"chromium", []string{"--app=" + rawurl, windowArg}},
		{"chromium-browser", []string{"--app=" + rawurl, windowArg}},
		{"firefox", []string{"--new-window", "--width=1280", "--height=720", rawurl}},
	}
	for _, c := range candidates {
		if _, err := exec.LookPath(c.bin); err == nil {
			cmd := exec.Command(c.bin, c.args...)
			if err := cmd.Start(); err == nil {
				return
			}
		}
	}
	_ = exec.Command("xdg-open", rawurl).Start()
}

// SteamOS has no uniform tray API; the desktop entry installed by
// install-steamos.sh serves as the persistent launcher instead.
func startTray(state *appState) {}
