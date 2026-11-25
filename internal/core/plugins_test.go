package core

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// 首次启动（没有 plugins 目录）要把内置插件落盘，用户才有可参照的文件。
func TestPluginsSeededOnFirstRun(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if len(cfg.Games) != 5 {
		t.Fatalf("want 5 built-in plugins (2 games + dns-split + quick-switch + ludonimbus), got %d", len(cfg.Games))
	}
	for _, id := range []string{"wuwa-global", "hsr-global", "dns-split"} {
		path := filepath.Join(dir, "plugins", id+".json")
		if _, err := os.Stat(path); err != nil {
			t.Fatalf("plugin file %s missing: %v", id, err)
		}
	}
	// 文件里必须带 id/name/features，直接拿来当模板用
	data, err := os.ReadFile(filepath.Join(dir, "plugins", "wuwa-global.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.ID != "wuwa-global" || doc.Name == "" || len(doc.Features) != 3 {
		t.Errorf("seeded plugin looks wrong: %+v", doc)
	}
	if doc.Enabled == nil || !*doc.Enabled {
		t.Error("seeded plugin should be enabled by default")
	}
}

// 丢一个新插件文件进去，重新扫描后应该出现并能参与路由。
func TestPluginFileAddedIsPickedUp(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	extra := `{
  "id": "zzz-global",
  "name": "绝区零国际服",
  "note": "测试插件",
  "features": [
    {"id": "prelogin", "name": "登录前全部请求", "action": "proxy", "enabled": true,
     "hosts": ["*.zenless.hoyoverse.com"]},
    {"id": "download", "name": "下载更新", "action": "direct",
     "hosts": ["*.zenless-download.example.net"]}
  ]
}`
	// 没写 enabled 字段：应视为启用
	if err := os.WriteFile(filepath.Join(dir, "plugins", "zzz-global.json"), []byte(extra), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := cfg.ReloadPlugins(); err != nil {
		t.Fatal(err)
	}

	g := gameByID(t, cfg, "zzz-global")
	if !g.Enabled {
		t.Error("plugin without explicit enabled should default to on")
	}
	if g.Source != "zzz-global.json" {
		t.Errorf("source file not tracked: %q", g.Source)
	}
	if d := cfg.Decide("api.zenless.hoyoverse.com", 443, ""); d.Action != "proxy" ||
		d.Rule != "game:zzz-global:prelogin" {
		t.Errorf("new plugin not routing: %s/%s", d.Action, d.Rule)
	}
	if d := cfg.Decide("cdn.zenless-download.example.net", 443, ""); d.Action != "direct" {
		t.Errorf("download host must stay direct: %s/%s", d.Action, d.Rule)
	}
}

// 插件总开关关掉后，代理规则失效，但下载直连仍然生效（防止误走代理）。
func TestPluginSwitchOffKeepsDownloadDirect(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()
	g := gameByID(t, cfg, "wuwa-global")
	featureByID(t, g, "prelogin").Enabled = true
	g.Enabled = false

	if d := cfg.Decide("api.aki-game2.net", 443, ""); d.Rule != "default" {
		t.Errorf("disabled plugin still proxying: %s/%s", d.Action, d.Rule)
	}
	if d := cfg.Decide("hw-pcdownload-aws.aki-game.net", 443, ""); d.Action != "direct" ||
		d.Rule != "game:wuwa-global:download" {
		t.Errorf("download pin lost when plugin disabled: %s/%s", d.Action, d.Rule)
	}
}

// 写坏的插件文件不能连累其它插件。
func TestBrokenPluginFileIgnored(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "plugins", "broken.json"), []byte("{not json"), 0o644); err != nil {
		t.Fatal(err)
	}
	games, err := LoadPlugins(dir)
	if err == nil {
		t.Error("expected an error for the broken file")
	}
	if len(games) != 5 {
		t.Fatalf("healthy plugins should still load, got %d", len(games))
	}
	// 重新扫描时坏文件不该把好插件清空
	if err := cfg.ReloadPlugins(); err != nil && len(cfg.Games) == 0 {
		t.Fatal(err)
	}
	if len(cfg.Games) != 5 {
		t.Errorf("rescan dropped healthy plugins: %d", len(cfg.Games))
	}
}

// 界面保存（PUT games）必须写回插件文件，重启后不能丢。
func TestSavingGamesWritesPluginFiles(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	games := cfg.GetGames()
	var wuwa GameProfile
	for _, g := range games {
		if g.ID == "wuwa-global" {
			wuwa = g
		}
	}
	wuwa.Enabled = false
	pre := featureByID(t, &wuwa, "prelogin")
	pre.Hosts = append(pre.Hosts, "custom.example.net")
	for i := range games {
		if games[i].ID == "wuwa-global" {
			games[i] = wuwa
		}
	}
	if err := cfg.ApplyPatch(ConfigPatch{Games: &games}); err != nil {
		t.Fatal(err)
	}

	raw, err := os.ReadFile(filepath.Join(dir, "plugins", "wuwa-global.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.Enabled == nil || *doc.Enabled {
		t.Error("plugin switch was not persisted")
	}
	if !hostMatchesAny(doc.Features[0].Hosts, "custom.example.net") {
		t.Errorf("host edit not written to plugin file: %v", doc.Features[0].Hosts)
	}

	reloaded, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	g := gameByID(t, reloaded, "wuwa-global")
	if g.Enabled {
		t.Error("plugin switch lost after reload")
	}
	if !hostMatchesAny(featureByID(t, g, "prelogin").Hosts, "custom.example.net") {
		t.Error("custom host lost after reload")
	}
}

// 插件私有设置（分路解析的上游、端口、名单）必须原样穿过核心：
// 界面保存 games 时核心会重写 plugins/<id>.json，设置不能被抹掉。
func TestPluginSettingsPassThrough(t *testing.T) {
	dir := t.TempDir()
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	settings := `{
  "binary": "C:/tools/dnscrypt-proxy.exe",
  "listen": "127.0.0.1:53",
  "domestic": ["alidns-doh", "dnspod"],
  "gfwlist": {"url": "https://example.org/gfwlist.txt", "domains": 42}
}`
	raw := `{
  "id": "dns-split",
  "kind": "dns",
  "name": "分路解析",
  "enabled": true,
  "settings": ` + settings + `,
  "features": [{"id": "doh", "name": "远端 DoH 经代理", "action": "proxy", "enabled": true,
                "hosts": ["1.1.1.1", "cloudflare-dns.com"]}]
}`
	path := filepath.Join(dir, "plugins", "dns-split.json")
	if err := os.WriteFile(path, []byte(raw), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := cfg.ReloadPlugins(); err != nil {
		t.Fatal(err)
	}
	before := gameByID(t, cfg, "dns-split")
	if before.Kind != GameKindDNS || len(before.Settings) == 0 {
		t.Fatalf("dns plugin not loaded: %+v", before)
	}

	// 界面保存一次 games（核心会把每个插件重写回文件）
	games := cfg.GetGames()
	if err := cfg.ApplyPatch(ConfigPatch{Games: &games}); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if len(doc.Settings) == 0 {
		t.Fatal("settings wiped by plugin rewrite")
	}
	var got map[string]interface{}
	if err := json.Unmarshal(doc.Settings, &got); err != nil {
		t.Fatal(err)
	}
	if got["listen"] != "127.0.0.1:53" || got["binary"] != `C:/tools/dnscrypt-proxy.exe` {
		t.Errorf("settings changed on round-trip: %+v", got)
	}
	if list, ok := got["domestic"].([]interface{}); !ok || len(list) != 2 {
		t.Errorf("settings list lost: %+v", got)
	}
}

// 老用户的插件目录里已经有 hsr-global.json，SeedPlugins 不会覆盖它，
// 所以清单升级只能靠 catalog 版本：加载时补上新增的「版本检测」，用户自己
// 加的域名要留着，功能开关要继承。
func TestPluginCatalogUpgradeAddsVersionCheck(t *testing.T) {
	dir := t.TempDir()
	legacy := `{
  "id": "hsr-global",
  "kind": "game",
  "name": "崩坏星穹铁道国际服",
  "enabled": true,
  "features": [
    {"id": "prelogin", "name": "登录前全部请求", "action": "proxy", "enabled": true,
     "hosts": ["*.hoyoverse.com", "custom.example.com"]},
    {"id": "download", "name": "下载更新", "action": "direct", "enabled": false,
     "hosts": ["*.starrails.com", "download-oss.hoyoverse.com", "mirror.example.net"]}
  ]
}`
	path := filepath.Join(dir, "plugins", "hsr-global.json")
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(legacy), 0o644); err != nil {
		t.Fatal(err)
	}

	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	hsr := gameByID(t, cfg, "hsr-global")
	ver := featureByID(t, hsr, "version")
	if ver.IsDirect() {
		t.Error("version check must be a proxy feature")
	}
	if !ver.Enabled {
		t.Error("upgraded version check should inherit the plugin's on state")
	}
	if len(ver.Hosts) == 0 {
		t.Fatal("upgraded version check has no hosts")
	}
	has := func(list []string, want string) bool {
		for _, h := range list {
			if h == want {
				return true
			}
		}
		return false
	}
	if !has(featureByID(t, hsr, "prelogin").Hosts, "custom.example.com") {
		t.Error("user host dropped from prelogin")
	}
	// catalog 7 新增的「第三方登录授权」也要补进来，并继承插件的开启状态。
	auth := featureByID(t, hsr, "auth")
	if auth.IsDirect() {
		t.Error("auth must be a proxy feature")
	}
	if !auth.Enabled {
		t.Error("upgraded auth should inherit the plugin's on state")
	}
	if !hostMatchesAny(auth.Hosts, "accounts.google.com") {
		t.Errorf("upgraded auth has no oauth hosts: %v", auth.Hosts)
	}
	if !has(featureByID(t, hsr, "download").Hosts, "mirror.example.net") {
		t.Error("user host dropped from download")
	}
	// 已废弃、解析不到的域名要从直连清单里清掉，否则请求必然 502。
	if has(featureByID(t, hsr, "download").Hosts, "download-oss.hoyoverse.com") {
		t.Error("retired host still pinned to direct")
	}

	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.Catalog != gamesCatalogVersion {
		t.Errorf("catalog not stamped: %d", doc.Catalog)
	}
	if len(doc.Features) != 4 {
		t.Errorf("want 4 features after upgrade, got %d", len(doc.Features))
	}

	// 第二次加载不应再变动（幂等）。
	cfg2, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	hsr2 := gameByID(t, cfg2, "hsr-global")
	if len(hsr2.Features) != 4 {
		t.Errorf("upgrade not idempotent: %d features", len(hsr2.Features))
	}
}

// 用户自己写的插件不在内置清单里，升级逻辑不能碰它。
func TestPluginCatalogUpgradeSkipsCustomPlugins(t *testing.T) {
	dir := t.TempDir()
	raw := `{
  "id": "my-own-tool",
  "kind": "tool",
  "name": "自制插件",
  "enabled": true,
  "features": [{"id": "web", "name": "网页", "action": "proxy", "enabled": true,
                "hosts": ["example.com"]}]
}`
	path := filepath.Join(dir, "plugins", "my-own-tool.json")
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(raw), 0o644); err != nil {
		t.Fatal(err)
	}
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	tool := gameByID(t, cfg, "my-own-tool")
	if len(tool.Features) != 1 {
		t.Errorf("custom plugin grew features: %v", tool.Features)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.Catalog != 0 {
		t.Errorf("custom plugin should not be stamped, got %d", doc.Catalog)
	}
}

// Steam AppID 只在游戏上架 Steam 时才有：鸣潮有（3513350），崩铁没有。
// 插件文件是运行时的唯一真相，所以这个字段必须能原样往返；老文件（catalog
// 落后）由内置清单补齐，用户手填过的值不被覆盖。
func TestPluginSteamAppID(t *testing.T) {
	dir := t.TempDir()
	legacy := `{
  "id": "wuwa-global",
  "kind": "game",
  "name": "鸣潮国际服",
  "enabled": true,
  "catalog": 5,
  "features": [
    {"id": "prelogin", "name": "登录前全部请求", "action": "proxy", "enabled": true,
     "hosts": ["*.aki-game.net"]}
  ]
}`
	path := filepath.Join(dir, "plugins", "wuwa-global.json")
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(legacy), 0o644); err != nil {
		t.Fatal(err)
	}

	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	wuwa := gameByID(t, cfg, "wuwa-global")
	if wuwa.SteamAppID != 3513350 {
		t.Errorf("wuwa SteamAppID not filled: %d", wuwa.SteamAppID)
	}
	if !wuwa.OnSteam() {
		t.Error("OnSteam() should be true for wuwa")
	}
	// 崩铁只有 HoYoPlay 版：内置清单里没有 AppID。
	for _, d := range DefaultGames() {
		if d.ID == "hsr-global" && (d.SteamAppID != 0 || d.OnSteam()) {
			t.Errorf("hsr must not carry a Steam AppID, got %d", d.SteamAppID)
		}
	}

	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc pluginDoc
	if err := json.Unmarshal(data, &doc); err != nil {
		t.Fatal(err)
	}
	if doc.SteamAppID != 3513350 {
		t.Errorf("steamAppId not written back to plugin file: %d", doc.SteamAppID)
	}

	// 用户手填的值优先：保存后再加载不能被内置清单改回默认。
	wuwa.SteamAppID = 1234567
	if err := SavePlugin(dir, *wuwa); err != nil {
		t.Fatal(err)
	}
	games, err := LoadPlugins(dir)
	if err != nil {
		t.Fatal(err)
	}
	var got int
	for _, g := range games {
		if g.ID == "wuwa-global" {
			got = g.SteamAppID
		}
	}
	if got != 1234567 {
		t.Errorf("user-set SteamAppID overwritten: %d", got)
	}
}

// 负数之类的垃圾值按"没有 Steam 版"处理，界面不会拿到一个点不开的 id。
func TestSteamAppIDSanitised(t *testing.T) {
	got := cleanGames([]GameProfile{{ID: "x", Name: "X", SteamAppID: -9}})
	if len(got) != 1 || got[0].SteamAppID != 0 {
		t.Fatalf("negative SteamAppID not cleared: %+v", got)
	}
}

// 老用户的插件目录是旧版本的产物：新版本加的功能插件（云存档+）不在里面，
// 升级后侧栏里就看不到。功能插件缺文件要自动补回；游戏插件是数据，用户删掉
// 就是不想加速它，不能补。链式热点已下线，不在补回清单里。
func TestMissingBuiltinsSeededOnUpgrade(t *testing.T) {
	dir := t.TempDir()
	if _, err := LoadConfig(filepath.Join(dir, "config.json")); err != nil {
		t.Fatal(err)
	}
	pluginsDir := filepath.Join(dir, "plugins")
	for _, id := range []string{"ludonimbus", "wuwa-global"} {
		if err := os.Remove(filepath.Join(pluginsDir, id+".json")); err != nil {
			t.Fatal(err)
		}
	}

	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"ludonimbus"} {
		if _, err := os.Stat(filepath.Join(pluginsDir, id+".json")); err != nil {
			t.Errorf("%s 应该在加载时被补回: %v", id, err)
		}
		found := false
		for _, g := range cfg.Games {
			if g.ID == id {
				found = true
			}
		}
		if !found {
			t.Errorf("%s 补回后没有进入插件清单", id)
		}
	}
	if _, err := os.Stat(filepath.Join(pluginsDir, "wuwa-global.json")); err == nil {
		t.Error("游戏插件被删掉后不该补回，那是用户的选择")
	}
}

// 链式热点已下线：老版本留在 plugins/ 里的 JSON 也不许再冒出来。
func TestHiddenHotspotPluginStaysHidden(t *testing.T) {
	dir := t.TempDir()
	if _, err := LoadConfig(filepath.Join(dir, "config.json")); err != nil {
		t.Fatal(err)
	}
	// 模拟老用户升级：磁盘上还留着一份 chain-hotspot.json。
	if err := SavePlugin(dir, DefaultHotspotPlugin()); err != nil {
		t.Fatal(err)
	}
	games, err := LoadPlugins(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, g := range games {
		if g.ID == HotspotPluginID {
			t.Fatal("隐藏插件不该被LoadPlugins读出来")
		}
	}
	cfg, err := LoadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, g := range cfg.Games {
		if g.ID == HotspotPluginID {
			t.Fatal("隐藏插件不该进入配置清单")
		}
	}
	for _, d := range DefaultPlugins() {
		if d.ID == HotspotPluginID {
			t.Fatal("隐藏插件不该留在默认播种清单里")
		}
	}
}

// 云存档+ 的默认设置：安装路径自动探测，不随程序启动。
func TestCloudSavePluginDefaults(t *testing.T) {
	p := DefaultCloudSavePlugin()
	if p.Kind != CloudSaveKind || p.ID != CloudSavePluginID {
		t.Fatalf("kind/id 不对: %+v", p)
	}
	// 引擎随包发布，没有安装路径也没有常驻进程，设置就该是空对象。
	var s map[string]any
	if err := json.Unmarshal(p.Settings, &s); err != nil {
		t.Fatal(err)
	}
	if len(s) != 0 {
		t.Errorf("默认设置应为空对象，实际 %s", string(p.Settings))
	}
	if len(p.Features) != 0 {
		t.Error("云存档+ 不参与域名路由，features 应为空")
	}
}
