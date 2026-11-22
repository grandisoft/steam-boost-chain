package core

import (
	"path/filepath"
	"testing"
)

func TestDefaultUpstreamIsSocks5Local(t *testing.T) {
	cfg, err := LoadConfig(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if got := cfg.UpstreamURL(); got != "socks5://127.0.0.1:61080" {
		t.Errorf("default upstream = %q, want socks5://127.0.0.1:61080", got)
	}
	p := cfg.Public()
	if p["proxyProtocol"] != "socks5" || p["proxyHost"] != "127.0.0.1" || p["proxyPort"] != 61080 {
		t.Errorf("default three-part upstream mismatch: %v", p)
	}
}

func TestUpstreamThreePartRoundTrip(t *testing.T) {
	cfg, err := LoadConfig(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	host := "1.2.3.4"
	port := 1080
	proto := "socks5"
	err = cfg.ApplyPatch(ConfigPatch{ProxyProtocol: &proto, ProxyHost: &host, ProxyPort: &port})
	if err != nil {
		t.Fatal(err)
	}
	if got := cfg.UpstreamURL(); got != "socks5://1.2.3.4:1080" {
		t.Errorf("upstream = %q, want socks5://1.2.3.4:1080", got)
	}
	p := cfg.Public()
	if p["proxyHost"] != host || p["proxyPort"] != port || p["proxyProtocol"] != proto {
		t.Errorf("public parts mismatch: %v", p)
	}
}

func TestLegacyUpstreamBackfill(t *testing.T) {
	cfg, err := LoadConfig(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := cfg.SetUpstream("http://example.com:7890"); err != nil {
		t.Fatal(err)
	}
	if err := cfg.Save(); err != nil {
		t.Fatal(err)
	}
	again, err := LoadConfig(cfg.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	p := again.Public()
	if p["proxyHost"] != "example.com" || p["proxyPort"] != 7890 || p["proxyProtocol"] != "http" {
		t.Errorf("legacy upstream not backfilled: %v", p)
	}
}

func TestNewOptionsPersist(t *testing.T) {
	cfg, err := LoadConfig(filepath.Join(t.TempDir(), "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	auto, tray, close := true, true, "tray"
	if err := cfg.ApplyPatch(ConfigPatch{Autostart: &auto, MinimizeToTray: &tray, CloseAction: &close}); err != nil {
		t.Fatal(err)
	}
	again, err := LoadConfig(cfg.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	if !again.Autostart || !again.MinimizeToTray || again.CloseAction != "tray" {
		t.Errorf("options not persisted: %+v", again)
	}
}
