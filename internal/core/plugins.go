package core

import (
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// pluginsDirName 是插件目录名，和 config.json 同级。
//
// 每个插件是 plugins/ 下的一个 JSON 文件：加一款游戏只需往这里丢一个文件，
// 重启程序或点界面上的「重新扫描」即可出现，不用改代码也不用改 config.json。
const pluginsDirName = "plugins"

// 插件文件名来自 id，限制字符集避免用户写出诡异的路径。
var pluginIDPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,63}$`)

// PluginsDir returns <baseDir>/plugins.
func PluginsDir(baseDir string) string {
	return filepath.Join(baseDir, pluginsDirName)
}

// pluginDoc is the on-disk shape of a plugin file. Enabled 用指针是为了区分
// "用户写了 enabled:false" 与 "用户根本没写这个字段"——后者应按启用处理，
// 否则手写的插件文件会莫名其妙不生效。
type pluginDoc struct {
	ID   string `json:"id"`
	Kind string `json:"kind,omitempty"`
	Name string `json:"name"`
	Note string `json:"note,omitempty"`
	// SteamAppID 与 GameProfile 同名字段一一对应：上架 Steam 的游戏才写。
	SteamAppID int           `json:"steamAppId,omitempty"`
	Enabled    *bool         `json:"enabled,omitempty"`
	Features   []GameFeature `json:"features"`
	// 插件私有设置原样进出：核心不解析，只保证界面写进去的东西不会被
	// 下一次保存（config.games 回写 plugins/<id>.json）抹掉。
	Settings json.RawMessage `json:"settings,omitempty"`
	// Catalog 记录写这份文件时的内置清单版本。加载时若低于当前版本，会把
	// 新增的功能与新域名合并进来再写回——否则插件目录一旦存在，老用户就
	// 永远拿不到后来加的域名了（SeedPlugins 不覆盖已有文件）。
	Catalog int `json:"catalog,omitempty"`
}

// hiddenPluginIDs 是不再对外的插件。旧版本留在 plugins/ 目录里的文件仍会被
// 跳过：既不出现在配置/界面里，也不会被自动接管拉起来。代码保留在仓库里，
// 想恢复时从这里删掉 id 即可。
var hiddenPluginIDs = map[string]bool{
	HotspotPluginID: true, // 链式热点：实测接管不到热点流量，暂时下线
}

// LoadPlugins reads every *.json in the plugins directory.
//
// 单个插件文件写坏了不会拖累其它插件：坏文件被跳过，错误通过返回值报告，
// 调用方通常只在"一个都没加载成功"时才需要在意它。hiddenPluginIDs 里的插件
// 会被静默忽略——老用户升级上来时目录里还留着它的 JSON，但不能再冒出来。
func LoadPlugins(baseDir string) ([]GameProfile, error) {
	dir := PluginsDir(baseDir)
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	games := make([]GameProfile, 0, len(entries))
	var errs []error
	for _, entry := range entries {
		if entry.IsDir() || !strings.HasSuffix(strings.ToLower(entry.Name()), ".json") {
			continue
		}
		path := filepath.Join(dir, entry.Name())
		data, err := os.ReadFile(path)
		if err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", entry.Name(), err))
			continue
		}
		var doc pluginDoc
		if err := json.Unmarshal(data, &doc); err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", entry.Name(), err))
			continue
		}
		id := strings.TrimSpace(doc.ID)
		if id == "" {
			id = strings.TrimSuffix(entry.Name(), filepath.Ext(entry.Name()))
		}
		if hiddenPluginIDs[id] {
			continue
		}
		enabled := true
		if doc.Enabled != nil {
			enabled = *doc.Enabled
		}
		profile := GameProfile{
			ID:         id,
			Kind:       doc.Kind,
			Name:       doc.Name,
			Note:       doc.Note,
			SteamAppID: doc.SteamAppID,
			Enabled:    enabled,
			Source:     entry.Name(),
			Features:   doc.Features,
			Settings:   doc.Settings,
		}
		// 内置插件的域名清单会随版本演进。插件文件是运行时的唯一真相，
		// 所以这里按 catalog 版本合并新增的功能与域名，并立刻写回。
		if def, ok := builtinCatalog()[id]; ok && doc.Catalog < gamesCatalogVersion {
			upgradePluginProfile(&profile, def)
			if profile.Kind == "" {
				profile.Kind = def.Kind
			}
			if err := SavePlugin(baseDir, profile); err != nil {
				errs = append(errs, fmt.Errorf("%s: 升级写回失败: %w", entry.Name(), err))
			}
		}
		games = append(games, profile)
	}
	games = cleanGames(games)
	sort.SliceStable(games, func(i, j int) bool { return games[i].ID < games[j].ID })
	return games, errors.Join(errs...)
}

// SeedPlugins writes the built-in profiles to the plugins directory once, so
// users can see (and copy) a working example instead of guessing the format.
// 已存在的同名文件不会被覆盖——那是用户的地盘。
func SeedPlugins(baseDir string, games []GameProfile) error {
	if len(games) == 0 || baseDir == "" {
		return nil
	}
	// 先规范化：写出去的文件应该和运行时加载后的形态一致（kind、默认功能名等）。
	games = cleanGames(games)
	dir := PluginsDir(baseDir)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	for _, g := range games {
		name, ok := pluginFileName(g.ID)
		if !ok {
			continue
		}
		path := filepath.Join(dir, name)
		if _, err := os.Stat(path); err == nil {
			continue
		}
		if err := writePluginFile(path, g); err != nil {
			return err
		}
	}
	return nil
}

// SavePlugin persists one profile into plugins/<id>.json.
func SavePlugin(baseDir string, g GameProfile) error {
	name, ok := pluginFileName(g.ID)
	if !ok {
		// id 不合法（比如用户手写的文件用了中文 id）时退回它原来的文件名，
		// 免得一个文件把整次保存拖垮。
		fallback := strings.ToLower(strings.TrimSpace(g.Source))
		if strings.HasSuffix(fallback, ".json") && !strings.ContainsAny(fallback, `/\:`) {
			name, ok = fallback, true
		}
	}
	if !ok {
		return fmt.Errorf("插件 id 只能用小写字母、数字、下划线和短横线: %q", g.ID)
	}
	if baseDir == "" {
		return nil
	}
	dir := PluginsDir(baseDir)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	return writePluginFile(filepath.Join(dir, name), g)
}

// seedMissingBuiltins 把插件目录里缺失的**非游戏**内置插件补回去。
//
// 插件文件是运行时的唯一真相，老用户升级上来时目录里只有他当初那份清单，
// 新版本加的功能（链式热点、云存档+）根本不会出现。所以每类功能插件缺文件
// 就补一份；不想用请在界面上关开关——删掉文件下次启动会被补回。
func seedMissingBuiltins(baseDir string) {
	if baseDir == "" {
		return
	}
	dir := PluginsDir(baseDir)
	var missing []GameProfile
	for _, def := range DefaultPlugins() {
		// 游戏插件是数据，用户删了就是不想加速这款游戏，别补。内置游戏的 kind
		// 字段本来就是空的（cleanGames 才补成 "game"），这里必须一起判断。
		if kind := strings.ToLower(strings.TrimSpace(def.Kind)); kind == "" || kind == GameKindGame {
			continue
		}
		name, ok := pluginFileName(def.ID)
		if !ok {
			continue
		}
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			missing = append(missing, def)
		}
	}
	if len(missing) == 0 {
		return
	}
	if err := SeedPlugins(baseDir, missing); err != nil {
		log.Printf("plugins: 补写内置插件失败: %v", err)
	}
}

// builtinCatalog 把内置清单按 id 建索引，供插件文件升级时对照。
func builtinCatalog() map[string]GameProfile {
	defs := DefaultPlugins()
	out := make(map[string]GameProfile, len(defs))
	for _, d := range defs {
		out[d.ID] = d
	}
	return out
}

// retiredHosts 是清单里已经废弃的域名。升级内置插件时从功能里删掉——它们
// 实测没有 A 记录（download-oss.hoyoverse.com 就是），留在直连清单里只会让
// 请求打到死路（502 no such host），还不如落回通配走代理。
var retiredHosts = map[string]bool{
	"download-oss.hoyoverse.com": true,
}

// upgradePluginProfile 把默认清单里新增的功能与域名并进已有插件。
//
// 规则与 upgradeGames 一致：域名取"默认 ∪ 旧清单"，用户自己加的不会被删；
// 新增的代理功能继承插件当前的开关状态（开着就一起开、关着就一起关），
// 直连功能保留默认值——它本来就始终生效，不看开关。
func upgradePluginProfile(g *GameProfile, def GameProfile) {
	// Steam AppID 是事实性字段而不是偏好：插件文件里没有、内置清单里有，
	// 就补上（老用户升级后不用手改文件）。用户自己填过的保持不动。
	if g.SteamAppID == 0 && def.SteamAppID > 0 {
		g.SteamAppID = def.SteamAppID
	}
	on := g.Enabled
	if !on {
		// 插件总开关关着，但功能可能单独开着（界面允许这种组合）
		for _, f := range g.Features {
			if !f.IsDirect() && f.Enabled {
				on = true
				break
			}
		}
	}
	byID := make(map[string]int, len(g.Features))
	for i, f := range g.Features {
		byID[f.ID] = i
	}
	defIDs := make(map[string]bool, len(def.Features))
	merged := make([]GameFeature, 0, len(def.Features)+len(g.Features))
	for _, d := range def.Features {
		defIDs[d.ID] = true
		i, ok := byID[d.ID]
		if !ok {
			nf := d
			if !nf.IsDirect() {
				nf.Enabled = on
			}
			merged = append(merged, nf)
			continue
		}
		cur := g.Features[i]
		seen := make(map[string]bool, len(cur.Hosts))
		hosts := make([]string, 0, len(cur.Hosts)+len(d.Hosts))
		for _, h := range cur.Hosts {
			if retiredHosts[h] {
				continue
			}
			hosts = append(hosts, h)
			seen[h] = true
		}
		for _, h := range d.Hosts {
			if !seen[h] {
				hosts = append(hosts, h)
				seen[h] = true
			}
		}
		cur.Hosts = hosts
		merged = append(merged, cur)
	}
	// 用户自加的功能排在默认清单之后，保持它们原来的相对顺序。
	for _, f := range g.Features {
		if !defIDs[f.ID] {
			merged = append(merged, f)
		}
	}
	g.Features = merged
}

func writePluginFile(path string, g GameProfile) error {
	enabled := g.Enabled
	doc := pluginDoc{
		ID:         g.ID,
		Kind:       g.Kind,
		Name:       g.Name,
		Note:       g.Note,
		SteamAppID: g.SteamAppID,
		Enabled:    &enabled,
		Features:   g.Features,
		Settings:   g.Settings,
		Catalog:    gamesCatalogVersion,
	}
	data, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, append(data, '\n'), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func pluginFileName(id string) (string, bool) {
	id = strings.ToLower(strings.TrimSpace(id))
	if !pluginIDPattern.MatchString(id) {
		return "", false
	}
	return id + ".json", true
}

// attachPlugins 用插件目录的内容替换配置里的清单。
//
// 目录不存在（首次运行或从旧版本升级）时，把当前清单落盘成插件文件；目录
// 存在但为空，则尊重"用户把插件都删了"这个选择，不再重新播种。
func (c *Config) attachPlugins() {
	if c.BaseDir == "" {
		return
	}
	dir := PluginsDir(c.BaseDir)
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		seeds := append(DefaultPlugins(), c.GetGames()...)
		if err := SeedPlugins(c.BaseDir, seeds); err != nil {
			log.Printf("plugins: 写入内置插件失败: %v", err)
		}
		// 播种完马上以文件为准，免得内存里的清单比目录少一个（例如分路解析）。
		if games, err := LoadPlugins(c.BaseDir); err == nil && len(games) > 0 {
			c.rulesMu.Lock()
			c.Games = games
			c.rulesMu.Unlock()
			c.GamesVersion = gamesCatalogVersion
		}
		return
	}
	seedMissingBuiltins(c.BaseDir)
	games, err := LoadPlugins(c.BaseDir)
	if err != nil {
		log.Printf("plugins: %v", err)
	}
	if len(games) == 0 {
		if err != nil {
			// 目录里有文件但全读不出来：保留配置里的清单，避免把加速清空。
			return
		}
		c.rulesMu.Lock()
		c.Games = nil
		c.rulesMu.Unlock()
		return
	}
	c.rulesMu.Lock()
	c.Games = games
	c.rulesMu.Unlock()
	c.GamesVersion = gamesCatalogVersion
}

// ReloadPlugins 重新扫描插件目录（界面上的「重新扫描」按钮走后端这里）。
func (c *Config) ReloadPlugins() error {
	seedMissingBuiltins(c.BaseDir)
	games, err := LoadPlugins(c.BaseDir)
	if err != nil && len(games) == 0 {
		return err
	}
	c.rulesMu.Lock()
	c.Games = games
	c.rulesMu.Unlock()
	c.GamesVersion = gamesCatalogVersion
	return c.Save()
}
