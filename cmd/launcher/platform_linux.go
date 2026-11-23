//go:build linux

package main

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"steamboostchain/internal/core"
)

type linuxBackup struct {
	Kioslaverc []byte            `json:"kioslaverc"`
	HasKde     bool              `json:"hasKde"`
	GSettings  map[string]string `json:"gsettings"`
}

func backupPath(cfg *core.Config) string {
	return filepath.Join(cfg.BaseDir, "proxy-backup-steamos.json")
}

func autoStartFile() string {
	return filepath.Join(home(), ".config", "autostart", "steam-boost-chain.desktop")
}

func setAutoStart(enabled bool, exePath string) error {
	file := autoStartFile()
	if !enabled {
		if err := os.Remove(file); err != nil && !os.IsNotExist(err) {
			return err
		}
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
		return err
	}
	content := "[Desktop Entry]\nType=Application\nName=Steam Boost Chain\nComment=Steam 网页走代理，下载保持直连\nExec=" + exePath + " -autostart\nHidden=false\nNoDisplay=false\nX-GNOME-Autostart-enabled=true\n"
	return os.WriteFile(file, []byte(content), 0o644)
}

func isAutoStartEnabled(exePath string) bool {
	_, err := os.Stat(autoStartFile())
	return err == nil
}

func home() string {
	if h := os.Getenv("HOME"); h != "" {
		return h
	}
	h, _ := os.UserHomeDir()
	return h
}

func configureProxy(cfg *core.Config) error {
	b := linuxBackup{GSettings: map[string]string{}}
	kdeFile := filepath.Join(home(), ".config", "kioslaverc")
	if data, err := os.ReadFile(kdeFile); err == nil {
		b.Kioslaverc = data
		b.HasKde = true
	}
	if _, err := exec.LookPath("gsettings"); err == nil {
		keys := []string{"mode", "http host", "http port", "https host", "https port"}
		for _, k := range keys {
			out, err := exec.Command("gsettings", append([]string{"get", "org.gnome.system.proxy"}, strings.Fields(k)...)...).Output()
			if err == nil {
				b.GSettings[k] = strings.TrimSpace(string(out))
			}
		}
	}
	data, _ := json.MarshalIndent(b, "", "  ")
	_ = os.WriteFile(backupPath(cfg), append(data, '\n'), 0o600)

	server := "http://" + cfg.Listen
	host := "127.0.0.1"
	port := strings.TrimPrefix(cfg.Listen, "127.0.0.1:")
	if port == cfg.Listen {
		parts := strings.Split(cfg.Listen, ":")
		port = parts[len(parts)-1]
	}
	noProxy := cfg.NoProxyList()

	// KDE Plasma (SteamOS desktop mode).
	if _, err := exec.LookPath("kwriteconfig5"); err == nil {
		writes := [][]string{
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "ProxyType", "1"},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "httpProxy", server},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "httpsProxy", server},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "noProxyFor", noProxy},
		}
		for _, args := range writes {
			if out, err := exec.Command("kwriteconfig5", args...).CombinedOutput(); err != nil {
				fmt.Println("  kwriteconfig5:", strings.TrimSpace(string(out)))
			}
		}
	} else if _, err := exec.LookPath("kwriteconfig6"); err == nil {
		writes := [][]string{
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "ProxyType", "1"},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "httpProxy", server},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "httpsProxy", server},
			{"--file", "kioslaverc", "--group", "Proxy Settings", "--key", "noProxyFor", noProxy},
		}
		for _, args := range writes {
			_ = exec.Command("kwriteconfig6", args...).Run()
		}
	}

	// GNOME settings, if present.
	if _, err := exec.LookPath("gsettings"); err == nil {
		sets := map[string]string{
			"mode":       "'manual'",
			"http host":  fmt.Sprintf("'%s'", host),
			"http port":  port,
			"https host": fmt.Sprintf("'%s'", host),
			"https port": port,
		}
		for _, k := range []string{"mode", "http host", "http port", "https host", "https port"} {
			args := append([]string{"set", "org.gnome.system.proxy"}, strings.Fields(k)...)
			args = append(args, sets[k])
			_ = exec.Command("gsettings", args...).Run()
		}
	}
	return nil
}

func restoreProxy(cfg *core.Config) error {
	data, err := os.ReadFile(backupPath(cfg))
	if err != nil {
		return nil
	}
	var b linuxBackup
	if err := json.Unmarshal(data, &b); err != nil {
		return err
	}
	kdeFile := filepath.Join(home(), ".config", "kioslaverc")
	if b.HasKde {
		_ = os.WriteFile(kdeFile, b.Kioslaverc, 0o644)
	} else {
		// Remove only the keys we own from the Proxy Settings section.
		if _, err := exec.LookPath("kwriteconfig5"); err == nil {
			for _, k := range []string{"ProxyType", "httpProxy", "httpsProxy", "noProxyFor"} {
				_ = exec.Command("kwriteconfig5", "--file", "kioslaverc", "--group", "Proxy Settings", "--key", k, "--delete").Run()
			}
		}
	}
	if _, err := exec.LookPath("gsettings"); err == nil {
		for k, v := range b.GSettings {
			args := append([]string{"set", "org.gnome.system.proxy"}, strings.Fields(k)...)
			args = append(args, v)
			_ = exec.Command("gsettings", args...).Run()
		}
	}
	_ = os.Remove(backupPath(cfg))
	return nil
}

func detectSteam() (string, error) {
	if p, err := exec.LookPath("steam"); err == nil {
		return p, nil
	}
	for _, p := range []string{
		filepath.Join(home(), ".local", "share", "Steam", "steam.sh"),
		filepath.Join(home(), ".steam", "steam.sh"),
		"/usr/bin/steam", "/usr/games/steam",
	} {
		if _, err := os.Stat(p); err == nil {
			return p, nil
		}
	}
	return "", fmt.Errorf("未找到 Steam，请安装或使用 --steam 指定路径")
}

func prepareCmd(cmd *exec.Cmd) {}

func installCA(certPath string) error {
	if _, err := os.Stat(certPath); err != nil {
		return fmt.Errorf("未找到 CA 证书 %s", certPath)
	}
	dir := filepath.Join(home(), ".local", "share", "ca-certificates")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	data, err := os.ReadFile(certPath)
	if err != nil {
		return err
	}
	_ = os.WriteFile(filepath.Join(dir, "steam-boost-chain-ca.crt"), data, 0o644)
	// Chromium/CEF on Linux uses the NSS database.
	if _, err := exec.LookPath("certutil"); err == nil {
		nss := filepath.Join(home(), ".pki", "nssdb")
		_ = os.MkdirAll(nss, 0o700)
		cmd := exec.Command("certutil", "-d", "sql:"+nss, "-A", "-t", "C,,", "-n", "Steam Boost Chain Local CA", "-i", certPath)
		if out, err := cmd.CombinedOutput(); err != nil {
			return fmt.Errorf("NSS 导入失败: %v (%s)", err, strings.TrimSpace(string(out)))
		}
		return nil
	}
	return fmt.Errorf("证书已复制到 %s，但缺少 certutil；请手动执行 update-ca-certificates 或导入到 NSS 库", dir)
}
