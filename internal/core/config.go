package core

import (
	"encoding/json"
	"fmt"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
)

// Rule is a single routing rule. First matching rule wins.
type Rule struct {
	Name   string   `json:"name"`
	Action string   `json:"action"` // proxy | direct | block
	Hosts  []string `json:"hosts"`
	Paths  []string `json:"paths,omitempty"`
	Ports  []int    `json:"ports,omitempty"`
}

// Config is the on-disk configuration shared by the core and both launchers.
type Config struct {
	Listen         string        `json:"listen"`
	ControlListen  string        `json:"controlListen"`
	GuiListen      string        `json:"guiListen"`
	Upstream       string        `json:"upstream"`
	ProxyProtocol  string        `json:"proxyProtocol"` // http | https | socks5 | socks5h | ""
	ProxyHost      string        `json:"proxyHost"`
	ProxyPort      int           `json:"proxyPort"`
	Autostart      bool          `json:"autostart"`
	MinimizeToTray bool          `json:"minimizeToTray"`
	CloseAction    string        `json:"closeAction"`   // exit | tray
	Mode           string        `json:"mode"`          // auto | tunnel | mitm
	DefaultAction  string        `json:"defaultAction"` // direct | proxy | block
	LogDir         string        `json:"logDir"`
	Retention      int           `json:"retention"`
	Rules          []Rule        `json:"rules"`
	Bypass         []string      `json:"bypass"`
	Games          []GameProfile `json:"games"`
	GamesVersion   int           `json:"gamesVersion"`

	BaseDir    string `json:"-"`
	ConfigPath string `json:"-"`

	mu       sync.RWMutex
	setMu    sync.RWMutex
	rulesMu  sync.RWMutex
	upstream string
}

// ConfigPatch contains the settings that can be changed while running.
type ConfigPatch struct {
	Upstream       *string        `json:"upstream"`
	ProxyProtocol  *string        `json:"proxyProtocol"`
	ProxyHost      *string        `json:"proxyHost"`
	ProxyPort      *int           `json:"proxyPort"`
	Autostart      *bool          `json:"autostart"`
	MinimizeToTray *bool          `json:"minimizeToTray"`
	CloseAction    *string        `json:"closeAction"`
	Mode           *string        `json:"mode"`
	DefaultAction  *string        `json:"defaultAction"`
	Rules          *[]Rule        `json:"rules"`
	Bypass         *[]string      `json:"bypass"`
	Games          *[]GameProfile `json:"games"`
}

// DefaultConfig returns the shipped configuration.
//
// The important part for Steam: only web/UI domains are sent to the upstream
// proxy. Game/content delivery domains are explicitly forced to DIRECT, and
// anything unrecognised falls back to DIRECT as well. Steam's P2P and CM
// traffic never enters an HTTP proxy in the first place.
func DefaultConfig() *Config {
	return &Config{
		Listen:         "127.0.0.1:18888",
		ControlListen:  "127.0.0.1:18889",
		GuiListen:      "127.0.0.1:18890",
		Upstream:       "socks5://127.0.0.1:61080",
		ProxyProtocol:  "socks5",
		ProxyHost:      "127.0.0.1",
		ProxyPort:      61080,
		Autostart:      false,
		MinimizeToTray: true,
		CloseAction:    "exit",
		Mode:           "auto",
		DefaultAction:  "direct",
		LogDir:         "logs",
		Retention:      1000,
		Rules: []Rule{
			{
				Name:   "steam-web-ui",
				Action: "proxy",
				Hosts: []string{
					"store.steampowered.com",
					"steamcommunity.com", "*.steamcommunity.com",
					"help.steampowered.com",
					"api.steampowered.com",
					"login.steampowered.com", "login.steamcommunity.com",
					"partner.steamgames.com", "steamgames.com",
					"www.steampowered.com", "steampowered.com",
					"steamcdn-a.akamaihd.net", "steamcommunity-a.akamaihd.net",
					"steamuserimages-a.akamaihd.net",
					"*.steamusercontent.com", "steamusercontent.com",
					"*.steamstatic.com", "steamstatic.com",
				},
			},
			{
				Name:   "steam-downloads-direct",
				Action: "direct",
				Hosts: []string{
					"*.steamcontent.com", "steamcontent.com",
					"*.steamserver.net", "steamserver.net",
					"*.cs.steampowered.com", "cs.steampowered.com",
					"*.steamcdn-a.akamaihd.net.edgesuite.net",
					"download.steampowered.com",
					"media.steampowered.com",
				},
			},
			{
				Name:   "steam-local-direct",
				Action: "direct",
				Hosts: []string{
					"steamloopback.host", "localhost", "*.localhost",
					"127.0.0.1", "::1", "*.local",
				},
			},
		},
		Bypass: []string{
			"localhost", "127.0.0.1", "::1", "*.local",
			"steamloopback.host",
			"*.steamcontent.com", "steamcontent.com",
			"*.steamserver.net", "steamserver.net",
			"*.cs.steampowered.com", "cs.steampowered.com",
			"download.steampowered.com", "media.steampowered.com",
		},
		Games:        DefaultGames(),
		GamesVersion: gamesCatalogVersion,
	}
}

// LoadConfig reads config.json, creating a default one on first run.
func LoadConfig(path string) (*Config, error) {
	if path == "" {
		exe, err := os.Executable()
		if err != nil {
			return nil, err
		}
		path = filepath.Join(filepath.Dir(exe), "config.json")
	}
	abs, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	cfg := DefaultConfig()
	cfg.ConfigPath = abs
	cfg.BaseDir = filepath.Dir(abs)

	data, err := os.ReadFile(abs)
	if os.IsNotExist(err) {
		// Drop the placeholder rule from the shipped defaults.
		cfg.Rules = cleanRules(cfg.Rules)
		cfg.normalize()
		cfg.attachPlugins()
		if err := cfg.Save(); err != nil {
			return nil, fmt.Errorf("create default config: %w", err)
		}
		return cfg, nil
	}
	if err != nil {
		return nil, err
	}
	// Detect which upstream representation the file actually contains. Without
	// this, an old config with only "upstream" would inherit the new default
	// three-part fields and get silently overwritten on normalize.
	var raw map[string]json.RawMessage
	_ = json.Unmarshal(data, &raw)
	_, hasProto := raw["proxyProtocol"]
	_, hasHost := raw["proxyHost"]
	_, hasPort := raw["proxyPort"]
	hasParts := hasProto || hasHost || hasPort

	// Use a typed decode onto defaults so omitted fields keep their defaults.
	if err := json.Unmarshal(data, cfg); err != nil {
		return nil, fmt.Errorf("parse %s: %w", abs, err)
	}
	if !hasParts {
		// File uses the legacy single-string form: clear the default parts so
		// normalize() backfills them from "upstream" instead of overriding it.
		cfg.ProxyProtocol = ""
		cfg.ProxyHost = ""
		cfg.ProxyPort = 0
	}
	cfg.Rules = cleanRules(cfg.Rules)
	cfg.normalize()
	cfg.attachPlugins()
	return cfg, nil
}

func cleanRules(rules []Rule) []Rule {
	out := make([]Rule, 0, len(rules))
	for _, r := range rules {
		clean := make([]string, 0, len(r.Hosts))
		for _, h := range r.Hosts {
			if strings.HasSuffix(h, ".invalid") {
				continue
			}
			clean = append(clean, h)
		}
		r.Hosts = clean
		if len(r.Hosts) > 0 {
			out = append(out, r)
		}
	}
	return out
}

func (c *Config) normalize() {
	if c.Listen == "" {
		c.Listen = "127.0.0.1:18888"
	}
	if c.ControlListen == "" {
		c.ControlListen = "127.0.0.1:18889"
	}
	if c.GuiListen == "" {
		c.GuiListen = "127.0.0.1:18890"
	}
	upRaw := strings.TrimSpace(c.Upstream)
	// Legacy single-string configs arrive with empty parts; backfill from the
	// URL before the default-value pass below.
	if c.ProxyHost == "" && upRaw != "" {
		if u, err := url.Parse(upRaw); err == nil && u.Host != "" {
			c.ProxyProtocol = u.Scheme
			c.ProxyHost = u.Hostname()
			if p, err := strconv.Atoi(u.Port()); err == nil {
				c.ProxyPort = p
			}
		}
	}
	if c.ProxyProtocol == "" {
		c.ProxyProtocol = "http"
	}
	if c.ProxyPort == 0 {
		c.ProxyPort = 7890
	}
	if c.CloseAction != "tray" {
		c.CloseAction = "exit"
	}
	if c.Mode == "" {
		c.Mode = "auto"
	}
	if c.DefaultAction == "" {
		c.DefaultAction = "direct"
	}
	if c.Retention <= 0 {
		c.Retention = 1000
	}
	c.DefaultAction = normalizeAction(c.DefaultAction)
	for i := range c.Rules {
		c.Rules[i].Action = normalizeAction(c.Rules[i].Action)
	}
	if c.Games == nil {
		c.Games = DefaultGames()
	}
	// 内置清单升级：低于当前版本时合并默认域名并继承开关状态
	c.Games = cleanGames(upgradeGames(cleanGames(c.Games), c.GamesVersion))
	c.GamesVersion = gamesCatalogVersion
	if !filepath.IsAbs(c.LogDir) {
		c.LogDir = filepath.Join(c.BaseDir, c.LogDir)
	}
	up := strings.TrimSpace(c.Upstream)
	if c.ProxyHost != "" {
		// Three-part fields are authoritative; keep credentials from the URL form.
		var userinfo string
		if u, err := url.Parse(up); err == nil && u.User != nil {
			userinfo = u.User.String() + "@"
		}
		host := strings.TrimSpace(c.ProxyHost)
		if c.ProxyPort > 0 && !strings.Contains(host, ":") {
			host = net.JoinHostPort(host, strconv.Itoa(c.ProxyPort))
		}
		c.Upstream = c.ProxyProtocol + "://" + userinfo + host
	} else if up != "" {
		// Backfill three-part fields from an existing upstream string.
		if u, err := url.Parse(up); err == nil {
			c.ProxyProtocol = u.Scheme
			c.ProxyHost = u.Hostname()
			if p, err := strconv.Atoi(u.Port()); err == nil {
				c.ProxyPort = p
			}
		}
	}
	c.mu.Lock()
	c.upstream = strings.TrimSpace(c.Upstream)
	c.mu.Unlock()
}

func normalizeAction(a string) string {
	switch strings.ToLower(strings.TrimSpace(a)) {
	case "proxy", "proxied":
		return "proxy"
	case "block", "deny":
		return "block"
	default:
		return "direct"
	}
}

// Save writes the configuration back to disk.
func (c *Config) Save() error {
	c.mu.RLock()
	c.Upstream = c.upstream
	c.mu.RUnlock()
	c.setMu.RLock()
	defer c.setMu.RUnlock()
	c.rulesMu.RLock()
	defer c.rulesMu.RUnlock()
	data, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(c.ConfigPath, append(data, '\n'), 0o644)
}

func (c *Config) UpstreamURL() string {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.upstream
}

func (c *Config) SetUpstream(s string) error {
	s = strings.TrimSpace(s)
	if s != "" {
		u, err := url.Parse(s)
		if err != nil || u.Host == "" ||
			(u.Scheme != "http" && u.Scheme != "https" && u.Scheme != "socks5" && u.Scheme != "socks5h") {
			return fmt.Errorf("invalid upstream (use http://, socks5:// or leave empty for direct)")
		}
	}
	c.mu.Lock()
	c.upstream = s
	c.Upstream = s
	c.mu.Unlock()

	// Keep the three-part fields in sync so Save() always produces a
	// self-consistent file, regardless of which representation was used.
	c.setMu.Lock()
	if s == "" {
		c.ProxyHost = ""
	} else if u, err := url.Parse(s); err == nil && u.Host != "" {
		c.ProxyProtocol = u.Scheme
		c.ProxyHost = u.Hostname()
		if p, err := strconv.Atoi(u.Port()); err == nil {
			c.ProxyPort = p
		}
	}
	c.setMu.Unlock()
	return nil
}

func (c *Config) GetMode() string {
	c.setMu.RLock()
	defer c.setMu.RUnlock()
	return c.Mode
}

func (c *Config) GetDefaultAction() string {
	c.setMu.RLock()
	defer c.setMu.RUnlock()
	return c.DefaultAction
}

// ApplyPatch updates runtime-editable settings and persists them.
func (c *Config) ApplyPatch(p ConfigPatch) error {
	partsChanged := p.ProxyProtocol != nil || p.ProxyHost != nil || p.ProxyPort != nil
	if partsChanged {
		c.setMu.Lock()
		if p.ProxyProtocol != nil {
			proto := strings.ToLower(strings.TrimSpace(*p.ProxyProtocol))
			if proto != "" {
				c.ProxyProtocol = proto
			}
		}
		if p.ProxyHost != nil {
			c.ProxyHost = strings.TrimSpace(*p.ProxyHost)
		}
		if p.ProxyPort != nil {
			c.ProxyPort = *p.ProxyPort
		}
		proto, host, port := c.ProxyProtocol, c.ProxyHost, c.ProxyPort
		c.setMu.Unlock()

		var upstream string
		if host != "" {
			if port <= 0 || port > 65535 {
				return fmt.Errorf("port must be between 1 and 65535")
			}
			userinfo := ""
			if u, err := url.Parse(c.UpstreamURL()); err == nil && u.User != nil {
				userinfo = u.User.String() + "@"
			}
			upstream = proto + "://" + userinfo + net.JoinHostPort(host, strconv.Itoa(port))
		}
		if err := c.SetUpstream(upstream); err != nil {
			return err
		}
	} else if p.Upstream != nil {
		if err := c.SetUpstream(*p.Upstream); err != nil {
			return err
		}
		c.setMu.Lock()
		if u, err := url.Parse(c.UpstreamURL()); err == nil && u.Host != "" {
			c.ProxyProtocol = u.Scheme
			c.ProxyHost = u.Hostname()
			if n, err := strconv.Atoi(u.Port()); err == nil {
				c.ProxyPort = n
			}
		} else {
			c.ProxyHost = ""
		}
		c.setMu.Unlock()
	}

	if p.Mode != nil {
		m := strings.ToLower(strings.TrimSpace(*p.Mode))
		if m != "auto" && m != "tunnel" && m != "mitm" {
			return fmt.Errorf("mode must be auto, tunnel or mitm")
		}
		c.setMu.Lock()
		c.Mode = m
		c.setMu.Unlock()
	}
	if p.DefaultAction != nil {
		a := normalizeAction(*p.DefaultAction)
		c.setMu.Lock()
		c.DefaultAction = a
		c.setMu.Unlock()
	}
	if p.CloseAction != nil {
		a := strings.ToLower(strings.TrimSpace(*p.CloseAction))
		if a != "exit" && a != "tray" {
			return fmt.Errorf("closeAction must be exit or tray")
		}
		c.setMu.Lock()
		c.CloseAction = a
		c.setMu.Unlock()
	}
	if p.Autostart != nil {
		c.setMu.Lock()
		c.Autostart = *p.Autostart
		c.setMu.Unlock()
	}
	if p.MinimizeToTray != nil {
		c.setMu.Lock()
		c.MinimizeToTray = *p.MinimizeToTray
		c.setMu.Unlock()
	}
	if p.Rules != nil {
		c.rulesMu.Lock()
		c.Rules = *p.Rules
		c.rulesMu.Unlock()
	}
	if p.Bypass != nil {
		c.rulesMu.Lock()
		c.Bypass = *p.Bypass
		c.rulesMu.Unlock()
	}
	if p.Games != nil {
		games := cleanGames(*p.Games)
		c.rulesMu.Lock()
		c.Games = games
		c.rulesMu.Unlock()
		// 用户显式保存过清单，认定为最新版本，不再自动合并默认域名
		c.GamesVersion = gamesCatalogVersion
		// 插件目录是清单的载体：界面上的保存要落到 plugins/<id>.json，
		// 否则下次启动会被旧文件覆盖回去。
		for _, g := range games {
			if err := SavePlugin(c.BaseDir, g); err != nil {
				return err
			}
		}
	}
	return c.Save()
}

// Public is the JSON view exposed to the GUI.
func (c *Config) GetRules() []Rule {
	c.rulesMu.RLock()
	defer c.rulesMu.RUnlock()
	return append([]Rule(nil), c.Rules...)
}

func (c *Config) GetBypass() []string {
	c.rulesMu.RLock()
	defer c.rulesMu.RUnlock()
	return append([]string(nil), c.Bypass...)
}

func (c *Config) Public() map[string]interface{} {
	c.setMu.RLock()
	proto, host, port := c.ProxyProtocol, c.ProxyHost, c.ProxyPort
	autostart, tray, closeAction := c.Autostart, c.MinimizeToTray, c.CloseAction
	c.setMu.RUnlock()
	return map[string]interface{}{
		"listen":         c.Listen,
		"controlListen":  c.ControlListen,
		"guiListen":      c.GuiListen,
		"upstream":       c.UpstreamURL(),
		"proxyProtocol":  proto,
		"proxyHost":      host,
		"proxyPort":      port,
		"autostart":      autostart,
		"minimizeToTray": tray,
		"closeAction":    closeAction,
		"mode":           c.GetMode(),
		"defaultAction":  c.GetDefaultAction(),
		"logDir":         c.LogDir,
		"retention":      c.Retention,
		"rules":          c.GetRules(),
		"bypass":         c.GetBypass(),
		"games":          c.GetGames(),
		"pluginsDir":     PluginsDir(c.BaseDir),
		"configPath":     c.ConfigPath,
	}
}

// NoProxyList returns the bypass list used by launchers.
func (c *Config) NoProxyList() string {
	parts := make([]string, 0, len(c.Bypass))
	for _, p := range c.Bypass {
		if p != "" {
			parts = append(parts, p)
		}
	}
	return strings.Join(parts, ",")
}
