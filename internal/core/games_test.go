package core

import (
	"path/filepath"
	"strings"
	"testing"
)

func gameByID(t *testing.T, cfg *Config, id string) *GameProfile {
	t.Helper()
	for i := range cfg.Games {
		if cfg.Games[i].ID == id {
			return &cfg.Games[i]
		}
	}
	t.Fatalf("game %q not found in defaults", id)
	return nil
}

func featureByID(t *testing.T, g *GameProfile, id string) *GameFeature {
	t.Helper()
	for i := range g.Features {
		if g.Features[i].ID == id {
			return &g.Features[i]
		}
	}
	t.Fatalf("feature %q not found in game %q", id, g.ID)
	return nil
}

func TestGamesShipDisabled(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()
	if len(cfg.Games) != 2 {
		t.Fatalf("want 2 shipped games, got %d", len(cfg.Games))
	}
	// 崩铁多一条「版本检测」，两款游戏各有一条「第三方登录授权」，
	// 鸣潮的版本检测并进了下载直连里。
	want := map[string][]string{
		"hsr-global":  {"version", "prelogin", "auth", "download"},
		"wuwa-global": {"prelogin", "auth", "download"},
	}
	for _, g := range cfg.Games {
		ids, ok := want[g.ID]
		if !ok {
			t.Fatalf("unexpected shipped game %q", g.ID)
		}
		if len(g.Features) != len(ids) {
			t.Errorf("%s: want %d features %v, got %d", g.ID, len(ids), ids, len(g.Features))
		}
		for _, id := range ids {
			featureByID(t, &g, id)
		}
		if d := featureByID(t, &g, "download"); !d.IsDirect() {
			t.Errorf("%s/download must be pinned to direct", g.ID)
		}
		for _, f := range g.Features {
			if f.IsDirect() {
				continue
			}
			if f.Enabled {
				t.Errorf("%s/%s should ship disabled", g.ID, f.ID)
			}
		}
	}
	// Disabled acceleration must not change the pre-login path...
	if d := cfg.Decide("api-os-takumi.hoyoverse.com", 443, ""); d.Rule != "default" || d.Action != "direct" {
		t.Errorf("disabled game changed routing: %s/%s", d.Action, d.Rule)
	}
	// ...while the patch CDN stays direct even with the switch on.
	if d := cfg.Decide("autopatchos.starrails.com", 443, ""); d.Action != "direct" || d.Rule != "game:hsr-global:download" {
		t.Errorf("download CDN not pinned: %s/%s", d.Action, d.Rule)
	}
}

func TestGameAccelerationRouting(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()

	hsr := gameByID(t, cfg, "hsr-global")
	pre := featureByID(t, hsr, "prelogin")
	if len(pre.Hosts) == 0 {
		t.Fatal("hsr prelogin host list is empty")
	}
	pre.Enabled = true

	cases := []struct {
		host string
	}{
		// Everything the launcher/SDK/account stack touches before login.
		{"hkrpg-sdk-os.hoyoverse.com"},
		{"account.hoyoverse.com"},
		{"hkrpg-launcher.hoyoverse.com"},
		{"api-os-takumi.hoyoverse.com"},
	}
	for _, c := range cases {
		got := cfg.Decide(c.host, 443, "")
		if got.Action != "proxy" || got.Rule != "game:hsr-global:prelogin" {
			t.Errorf("%s: got %s/%s, want proxy/game:hsr-global:prelogin", c.host, got.Action, got.Rule)
		}
	}

	// Patch downloads are matched first and stay direct while acceleration is on.
	for _, host := range []string{"autopatchos.starrails.com", "cdn.autopatchos.starrails.com"} {
		if got := cfg.Decide(host, 443, ""); got.Action != "direct" || got.Rule != "game:hsr-global:download" {
			t.Errorf("%s: got %s/%s, want direct/game:hsr-global:download", host, got.Action, got.Rule)
		}
	}
	// Unrelated hosts and existing Steam rules are untouched.
	if got := cfg.Decide("example.org", 443, ""); got.Rule != "default" {
		t.Errorf("unrelated host changed: %s/%s", got.Action, got.Rule)
	}
	if got := cfg.Decide("store.steampowered.com", 443, ""); got.Action != "proxy" || got.Rule != "steam-web-ui" {
		t.Errorf("steam rule changed: %s/%s", got.Action, got.Rule)
	}

	// Disabling again restores the default path for pre-login hosts.
	pre.Enabled = false
	if got := cfg.Decide("hkrpg-sdk-os.hoyoverse.com", 443, ""); got.Rule != "default" {
		t.Errorf("disabled feature still matched: %s/%s", got.Action, got.Rule)
	}
}

// 崩铁国际服的版本检测走代理：HoYoPlay 启动器先向 hyp-connect 问分支与包信息
// （tag / diff_tags / 清单地址），拿到结果才去 CDN 下载。这些接口在 Akamai 上，
// 国内解析不稳、握手常超时，直连就会卡在"检查更新"。下载仍然固定直连。
func TestHSRVersionCheckGoesProxy(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()

	hsr := gameByID(t, cfg, "hsr-global")
	ver := featureByID(t, hsr, "version")
	pre := featureByID(t, hsr, "prelogin")
	if len(ver.Hosts) == 0 {
		t.Fatal("hsr version host list is empty")
	}
	ver.Enabled = true
	pre.Enabled = true

	for _, host := range []string{
		"sg-hyp-api.hoyoverse.com",
		"hyp-api.hoyoverse.com",
		"launcher-webstatic.hoyoverse.com",
		"sg-public-data-api.hoyoverse.com",
	} {
		got := cfg.Decide(host, 443, "")
		if got.Action != "proxy" || got.Rule != "game:hsr-global:version" {
			t.Errorf("%s: got %s/%s, want proxy/game:hsr-global:version", host, got.Action, got.Rule)
		}
	}

	// 版本检测之后才是补丁下载：仍在 starrails.com，仍然直连。
	if got := cfg.Decide("autopatchos.starrails.com", 443, ""); got.Action != "direct" || got.Rule != "game:hsr-global:download" {
		t.Errorf("patch CDN no longer direct: %s/%s", got.Action, got.Rule)
	}
	// download-oss 已从直连清单移除（实测无 A 记录，留着只会把请求送去死路），
	// 它落回 hoyoverse 通配，因此跟着走代理。
	if got := cfg.Decide("download-oss.hoyoverse.com", 443, ""); got.Action != "proxy" {
		t.Errorf("download-oss should fall back to proxy, got %s/%s", got.Action, got.Rule)
	}

	// 只关「登录前全部请求」时，版本检测这一项依然独立生效。
	pre.Enabled = false
	if got := cfg.Decide("sg-hyp-api.hoyoverse.com", 443, ""); got.Action != "proxy" || got.Rule != "game:hsr-global:version" {
		t.Errorf("version check lost when prelogin off: %s/%s", got.Action, got.Rule)
	}
	// 反过来关掉版本检测，它不再代理（此时只有 prelogin 通配能命中）。
	ver.Enabled = false
	if got := cfg.Decide("sg-hyp-api.hoyoverse.com", 443, ""); got.Action != "direct" || got.Rule != "default" {
		t.Errorf("disabled version check still routing: %s/%s", got.Action, got.Rule)
	}
}

// 两款游戏的登录授权都归「第三方登录授权」管：登录页上点 Google / Apple /
// Facebook / X，实际授权发生在这些外部域名上，不在厂商通配里。不登记它们就会
// 按默认直连处理，表现为授权页一直转圈或回调 502。
func TestLoginAuthGoesProxy(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()

	for _, id := range []string{"wuwa-global", "hsr-global"} {
		auth := featureByID(t, gameByID(t, cfg, id), "auth")
		if auth.IsDirect() || len(auth.Hosts) == 0 {
			t.Fatalf("%s/auth must be a populated proxy feature", id)
		}
		for _, host := range []string{"accounts.google.com", "appleid.apple.com", "www.facebook.com", "api.x.com"} {
			if !hostMatchesAny(auth.Hosts, host) {
				t.Errorf("%s/auth missing host %s", id, host)
			}
		}
	}

	for _, id := range []string{"wuwa-global", "hsr-global"} {
		featureByID(t, gameByID(t, cfg, id), "auth").Enabled = true
	}
	for _, host := range []string{
		"accounts.google.com",
		"www.google.com", // 登录页的 reCAPTCHA
		"appleid.apple.com",
		"www.facebook.com",
		"api.x.com",
	} {
		got := cfg.Decide(host, 443, "")
		if got.Action != "proxy" || !strings.HasSuffix(got.Rule, ":auth") {
			t.Errorf("%s: got %s/%s, want proxy/*:auth", host, got.Action, got.Rule)
		}
	}

	// 授权走代理不能把下载拖下水：两款游戏的 CDN 仍然直连。
	for _, host := range []string{"autopatchos.starrails.com", "hw-pcdownload-aws.aki-game.net"} {
		if got := cfg.Decide(host, 443, ""); got.Action != "direct" {
			t.Errorf("%s must stay direct, got %s/%s", host, got.Action, got.Rule)
		}
	}

	// 关掉这一项就恢复默认直连（插件本身还开着）。
	for _, id := range []string{"wuwa-global", "hsr-global"} {
		featureByID(t, gameByID(t, cfg, id), "auth").Enabled = false
	}
	if got := cfg.Decide("accounts.google.com", 443, ""); got.Rule != "default" || got.Action != "direct" {
		t.Errorf("disabled auth still routing: %s/%s", got.Action, got.Rule)
	}
}

func TestDownloadPinnedEvenWhenDefaultProxies(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()
	cfg.DefaultAction = "proxy"

	for _, host := range []string{
		"autopatchos.starrails.com",
		"hw-pcdownload-aws.aki-game.net",
		"hw-pcdownload-qcloud.aki-game.net",
		"mirrors-package-mc.aki-game.net",
	} {
		if got := cfg.Decide(host, 443, ""); got.Action != "direct" {
			t.Errorf("%s must stay direct with defaultAction=proxy, got %s/%s", host, got.Action, got.Rule)
		}
	}
}

// 更新检测阶段的探测请求必须直连：aki-config-* 逐个试版本索引、cdn-*-hw-mc
// 拉清单，走代理会排进上游队列，客户端等不到就换域名，表现为卡在更新检测。
func TestWuwaUpdateProbeStaysDirect(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()
	featureByID(t, gameByID(t, cfg, "wuwa-global"), "prelogin").Enabled = true

	for _, host := range []string{
		"aki-config-aws.aki-game.net",
		"aki-config-huoshan.aki-game.net",
		"aki-config-qcloud.aki-game.net",
		"aki-config-akamai.aki-game.net",
		"aki-config-aws.aki-game2.net",
		"aki-config-huoshan.aki-game2.net",
		"aki-config-qcloud.aki-game2.net",
		"aki-config-akamai.aki-game2.net",
		"cdn-huoshan-hw-mc.aki-game.net",
		"cdn-akamai-hw-mc.aki-game.net",
		"cdn-akamai-hw-mc.aki-game2.net",
		"us-datareceiver.aki-game.net",
		"aki-gb-sdklog.kurogames.net",
		"hw-pcdownload-aws.aki-game.net",
	} {
		if got := cfg.Decide(host, 443, ""); got.Action != "direct" || got.Rule != "game:wuwa-global:download" {
			t.Errorf("%s: got %s/%s, want direct/game:wuwa-global:download", host, got.Action, got.Rule)
		}
	}

	// 账号、登录、网关仍然走代理。
	for _, host := range []string{
		"account.kurogames.com",
		"api.aki-game.net",
		"sdk.kurogame.net",
		"aki-gateway.aki-game.net",
	} {
		if got := cfg.Decide(host, 443, ""); got.Action != "proxy" || got.Rule != "game:wuwa-global:prelogin" {
			t.Errorf("%s: got %s/%s, want proxy/game:wuwa-global:prelogin", host, got.Action, got.Rule)
		}
	}
}

func TestUserRuleBeatsGameAcceleration(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()
	featureByID(t, gameByID(t, cfg, "wuwa-global"), "prelogin").Enabled = true

	cfg.Rules = append([]Rule{{
		Name:   "manual-direct",
		Action: "direct",
		Hosts:  []string{"account.kurogame.net"},
	}}, cfg.Rules...)

	if d := cfg.Decide("account.kurogame.net", 443, ""); d.Rule != "manual-direct" || d.Action != "direct" {
		t.Errorf("user rule should win: %s/%s", d.Action, d.Rule)
	}
}

func TestGamesPersistAndNormalize(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	cfg, err := LoadConfig(path)
	if err != nil {
		t.Fatal(err)
	}
	if len(cfg.Games) != 5 {
		t.Fatalf("default config should seed 2 games + dns-split + quick-switch + ludonimbus, got %d", len(cfg.Games))
	}
	for _, g := range cfg.Games {
		if g.ID == HotspotPluginID {
			t.Fatal("链式热点已下线，不该出现在默认清单里")
		}
	}

	games := cfg.GetGames()
	wuwaIdx := -1
	for i, g := range games {
		if g.ID == "wuwa-global" {
			wuwaIdx = i
		}
	}
	if wuwaIdx < 0 {
		t.Fatal("wuwa-global missing")
	}
	pre := featureByID(t, &games[wuwaIdx], "prelogin")
	pre.Enabled = true
	pre.Hosts = append(pre.Hosts, "  HTTPS://Example.COM/  ", "example.com")
	if err := cfg.ApplyPatch(ConfigPatch{Games: &games}); err != nil {
		t.Fatal(err)
	}

	reloaded, err := LoadConfig(path)
	if err != nil {
		t.Fatal(err)
	}
	got := featureByID(t, gameByID(t, reloaded, "wuwa-global"), "prelogin")
	if !got.Enabled {
		t.Error("enabled flag did not survive save/reload")
	}
	var found int
	for _, h := range got.Hosts {
		if h == "example.com" {
			found++
		}
	}
	if found != 1 {
		t.Errorf("expected one normalized example.com entry, got %d (%v)", found, got.Hosts)
	}
	if d := reloaded.Decide("example.com", 443, ""); d.Rule != "game:wuwa-global:prelogin" {
		t.Errorf("custom host not routed: %s/%s", d.Action, d.Rule)
	}
	// Direct features survive the round-trip with their action intact.
	if d := featureByID(t, gameByID(t, reloaded, "wuwa-global"), "download"); !d.IsDirect() {
		t.Error("download feature lost its direct action on reload")
	}
}

func TestLegacyGamesUpgrade(t *testing.T) {
	cfg := DefaultConfig()
	cfg.GamesVersion = 0
	cfg.Games = []GameProfile{{
		ID:   "hsr-global",
		Name: "崩坏星穹铁道国际服",
		Features: []GameFeature{
			{ID: "update", Name: "更新检测", Hosts: []string{"hkrpg-launcher.hoyoverse.com"}},
			{ID: "login", Name: "登录", Enabled: true, Hosts: []string{"custom.example.net"}},
		},
	}}
	cfg.normalize()

	g := gameByID(t, cfg, "hsr-global")
	pre := featureByID(t, g, "prelogin")
	if !pre.Enabled {
		t.Error("legacy login switch should carry over to prelogin")
	}
	// The current wildcard list is used, not the old narrow one.
	if !hostMatchesAny(pre.Hosts, "account.hoyoverse.com") {
		t.Errorf("upgraded profile missing vendor wildcard: %v", pre.Hosts)
	}
	// Custom hosts from the old profile are preserved.
	if !hostMatchesAny(pre.Hosts, "custom.example.net") {
		t.Errorf("legacy custom host was dropped: %v", pre.Hosts)
	}
	if d := cfg.Decide("custom.example.net", 443, ""); d.Rule != "game:hsr-global:prelogin" {
		t.Errorf("legacy host not routed: %s/%s", d.Action, d.Rule)
	}
	if _, ok := findFeature(g, "update"); ok {
		t.Error("legacy update feature should be gone")
	}
}

func findFeature(g *GameProfile, id string) (GameFeature, bool) {
	for _, f := range g.Features {
		if f.ID == id {
			return f, true
		}
	}
	return GameFeature{}, false
}

// 清单版本落后时，新内置域名（这里用 *.aki-game2.net 做代表）要自动补齐，
// 同时保留开关状态和用户自己加的域名。
func TestGamesCatalogUpgradeMergesHosts(t *testing.T) {
	cfg := DefaultConfig()
	cfg.GamesVersion = 1
	cfg.Games = []GameProfile{{
		ID:   "wuwa-global",
		Name: "鸣潮国际服",
		Features: []GameFeature{
			{ID: "prelogin", Name: "登录前全部请求", Action: ActionProxy, Enabled: true,
				Hosts: []string{"*.kurogame.net", "my.example.net"}},
			{ID: "download", Name: "下载更新", Action: ActionDirect,
				Hosts: []string{"hw-pcdownload-aws.aki-game.net"}},
		},
	}}
	cfg.normalize()

	g := gameByID(t, cfg, "wuwa-global")
	pre := featureByID(t, g, "prelogin")
	if !pre.Enabled {
		t.Error("switch state lost during catalog upgrade")
	}
	if !hostMatchesAny(pre.Hosts, "my.example.net") {
		t.Errorf("custom domain dropped: %v", pre.Hosts)
	}
	if !hostMatchesAny(pre.Hosts, "api.aki-game2.net") {
		t.Errorf("*.aki-game2.net missing after upgrade: %v", pre.Hosts)
	}
	if d := cfg.Decide("api.aki-game2.net", 443, ""); d.Action != "proxy" {
		t.Errorf("aki-game2 not accelerated: %s/%s", d.Action, d.Rule)
	}
	if d := cfg.Decide("hw-pcdownload-aws.aki-game.net", 443, ""); d.Action != "direct" {
		t.Errorf("download CDN must stay direct: %s/%s", d.Action, d.Rule)
	}
	if cfg.GamesVersion != gamesCatalogVersion {
		t.Errorf("catalog version not bumped: %d", cfg.GamesVersion)
	}
}

// 分路解析插件：远端 DoH 端点（域名或 IP）在插件与功能都开启时走代理，
// 关掉插件就回到默认走向——DNS over proxy 全靠这条规则。
func TestDNSPluginRoutesDoHViaProxy(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()

	dns := GameProfile{
		ID:      DNSPluginID,
		Kind:    GameKindDNS,
		Name:    "分路解析",
		Enabled: true,
		Features: []GameFeature{{
			ID:      DNSProxyFeatureID,
			Name:    "远端 DoH 经代理",
			Action:  ActionProxy,
			Enabled: true,
			Hosts:   []string{"1.1.1.1", "1.0.0.1", "cloudflare-dns.com", "dns.google"},
		}},
	}
	cfg.Games = append(cfg.Games, dns)

	for _, host := range []string{"1.1.1.1", "cloudflare-dns.com", "dns.google"} {
		got := cfg.Decide(host, 443, "")
		if got.Action != ActionProxy || got.Rule != "plugin:dns-split:doh" {
			t.Errorf("%s: got %s/%s, want proxy/plugin:dns-split:doh", host, got.Action, got.Rule)
		}
	}
	// 国内 DoH 端点不登记，保持默认直连，不能被顺带代理掉。
	if got := cfg.Decide("223.5.5.5", 443, ""); got.Action != ActionDirect {
		t.Errorf("domestic resolver hijacked: %s/%s", got.Action, got.Rule)
	}
	// 关掉插件后规则失效
	cfg.Games[len(cfg.Games)-1].Enabled = false
	if got := cfg.Decide("1.1.1.1", 443, ""); got.Rule != "default" {
		t.Errorf("disabled dns plugin still routing: %s/%s", got.Action, got.Rule)
	}
}
