package core

import (
	"encoding/json"
	"strings"
)

// Feature actions. "proxy" sends the request through the upstream proxy,
// "direct" pins it to the local direct dialer no matter what the other rules
// say.
const (
	ActionProxy  = "proxy"
	ActionDirect = "direct"
)

// GameFeature is one capability of a game client.
//
// A "proxy" feature covers everything the client fetches before the login
// succeeds (launcher, announcements, version index, SDK, account and gateway
// APIs). A "direct" feature pins the content CDN to the direct dialer so a
// multi-gigabyte patch never travels through the upstream proxy.
type GameFeature struct {
	ID      string   `json:"id"`               // prelogin | download
	Name    string   `json:"name"`             // 登录前全部请求 | 下载更新
	Action  string   `json:"action,omitempty"` // proxy (default) | direct
	Enabled bool     `json:"enabled"`          // ignored for direct features
	Hosts   []string `json:"hosts"`
}

// IsDirect reports whether the feature is pinned to the direct dialer.
func (f GameFeature) IsDirect() bool { return f.Action == ActionDirect }

// GameProfile groups the features of a single game client. One profile is one
// plugin: it is loaded from plugins/<id>.json and can be switched off as a
// whole in the UI.
type GameProfile struct {
	ID   string `json:"id"`
	Kind string `json:"kind,omitempty"` // 插件类型：game | dns
	Name string `json:"name"`
	Note string `json:"note,omitempty"`
	// SteamAppID 是这款游戏在 Steam 上的 AppID。上架了才填，0 表示没有 Steam 版
	// （例如只走 HoYoPlay 的崩铁国际服），界面据此决定要不要显示 Steam 那一行。
	SteamAppID int           `json:"steamAppId,omitempty"`
	Enabled    bool          `json:"enabled"`          // 插件总开关：关掉后该插件的代理规则全部失效
	Source     string        `json:"source,omitempty"` // 插件文件名，加载时回填，仅用于界面展示
	Features   []GameFeature `json:"features"`
	// Settings 是插件私有设置，核心不解释它的内容，只负责原样保存。
	// 「分路解析」这类插件把上游、端口、名单来源都放在这里，由界面读写。
	Settings json.RawMessage `json:"settings,omitempty"`
}

// GameKindGame 是游戏加速插件的类型：所有游戏加速插件共用同一套引擎
// （登录前请求走代理、下载更新直连），差别只在 features 里填了哪些域名。
const GameKindGame = "game"

// GameKindDNS 是「分路解析」这类插件：它自己带一个本地 DNS 服务，features
// 只用来登记"哪些 DoH 端点要走代理"，其余设置放在插件的 settings 里。
const GameKindDNS = "dns"

// 内置的分路解析插件与它的代理功能 id。
const (
	DNSPluginID       = "dns-split"
	SwitcherPluginID  = "quick-switch"
	DNSProxyFeatureID = "doh"
	// AuthFeatureID 是游戏插件里"第三方登录授权"的功能 id：鸣潮与崩铁的国际服
	// 都把登录的授权环节交给外部身份服务，域名不在厂商通配里，必须单独登记。
	AuthFeatureID = "auth"
)

// oauthHosts 是鸣潮 / 崩铁登录窗口会碰到的第三方账号授权域名。
//
// 这两款游戏的启动器都把「登录」拆成两步：先在自己域名上打开登录页，点第三方
// 按钮后再跳到 Google / Apple / Facebook / X 完成授权，回调回来才算登录成功。
// 这些域名不属于 kurogame / hoyoverse 通配，未命中任何规则时按"未知域名直连"
// 处理，国内直连必然超时或 502——现象就是登录页上点完授权一直转圈、或者授权后
// 回调页打不开。所以单列一条代理功能，跟着插件开关一起生效；下载直连规则仍然
// 优先匹配，不会被它影响。
var oauthHosts = []string{
	// Google：账号选择、人机校验（reCAPTCHA）与头像资源。
	"accounts.google.com",
	"www.google.com",
	"www.recaptcha.net",
	"apis.google.com",
	"www.gstatic.com",
	"ssl.gstatic.com",
	"*.googleusercontent.com",
	"www.googleapis.com",
	// Apple ID。
	"appleid.apple.com",
	"idmsa.apple.com",
	// Facebook。
	"www.facebook.com",
	"m.facebook.com",
	"graph.facebook.com",
	"connect.facebook.net",
	"*.fbcdn.net",
	// X（Twitter）。
	"x.com",
	"api.x.com",
	"api.twitter.com",
	"abs.twimg.com",
	// 登录页偶发的人机校验组件。
	"*.hcaptcha.com",
	"challenges.cloudflare.com",
}

// IsGame reports whether the profile belongs to the shared game engine.
// 空值按 game 处理，兼容早期没有 kind 字段的配置与插件文件。
func (g GameProfile) IsGame() bool { return g.Kind == "" || g.Kind == GameKindGame }

// OnSteam reports whether the profile carries a Steam AppID, i.e. the game is
// sold on Steam and can be launched with steam://rungameid/<appid>.
func (g GameProfile) OnSteam() bool { return g.SteamAppID > 0 }

// gamesCatalogVersion 是内置插件清单的版本号。配置里的版本低于它时，加载
// 过程会把清单升级到当前默认值（保留开关状态并合并用户自加的域名），这样
// 补域名不用让用户手动改配置。
//
// 6：内置插件开始记录 Steam AppID（鸣潮 3513350），老插件文件升级时补齐。
// 7：新增「第三方登录授权」功能（Google / Apple / Facebook / X 等），鸣潮与崩铁
// 各加一条代理规则，老插件文件升级时按当前开关状态补齐。
const gamesCatalogVersion = 7

// DefaultGames returns the shipped accelerator profiles.
//
// The proxy list is intentionally broad: any request the vendor serves before
// the login completes may be the one that fails on a bad route (launcher
// config, announcement banners, version index, SDK handshake, account login,
// gateway assignment), so the whole vendor domain family is proxied. The
// download/patch CDN is listed separately as a direct feature, which the
// router evaluates first, so a broad wildcard can never pull a 70 GB update
// through the proxy.
func DefaultGames() []GameProfile {
	return []GameProfile{
		{
			ID:   "wuwa-global",
			Name: "鸣潮国际服",
			// 2025-04-28 上架 Steam，国际服（KURO GAMES 自发行）。
			SteamAppID: 3513350,
			Enabled:    true,
			Note:       "Kuro Games 国际服启动器：启动器配置、公告、SDK、账号与登录（含 Google / Apple 等第三方授权）全部走代理；版本检测、资源清单与游戏包固定直连。",
			Features: []GameFeature{
				{
					ID:     "prelogin",
					Name:   "登录前全部请求",
					Action: ActionProxy,
					Hosts: []string{
						"*.wutheringwaves.com",
						"*.kurogames.com", "*.kurogames.net",
						"*.kurogame.com", "*.kurogame.net",
						"*.aki-game.net", "*.aki-game.com",
						"*.aki-game2.net",
						"*.aki.kuro.com",
					},
				},
				{
					// 登录授权：Kuro 账号体系本身在 *.kurogame.com 通配里，这里补的是
					// 登录页跳出去做 OAuth 的第三方域名（Google / Apple / Facebook / X）。
					ID:     AuthFeatureID,
					Name:   "第三方登录授权",
					Action: ActionProxy,
					Hosts:  append([]string(nil), oauthHosts...),
				},
				{
					ID:     "download",
					Name:   "下载更新与版本检测",
					Action: ActionDirect,
					Hosts: []string{
						// 版本检测与内容清单：aki-config-* 逐个探测版本索引、
						// cdn-*-hw-mc 拉 manifest。它们是国内 CDN 前置服务，
						// 直连 0.2~1.8s，走代理则要排进上游队列（并发时 3s 以上），
						// 客户端等不到就换下一个域名，表现为"卡在更新检测"。
						"aki-config-*.aki-game.net",
						"aki-config-*.aki-game2.net",
						"cdn-*-hw-mc.aki-game.net",
						"cdn-*-hw-mc.aki-game2.net",
						"hw-mc.aki-game.net",
						"hw-mc.aki-game2.net",
						// 遥测上报，不在登录关键路径上，不该占用上游连接。
						"us-datareceiver.aki-game.net",
						"aki-gb-sdklog.kurogames.net",
						// 游戏资源包与差异补丁。
						"hw-pcdownload-aws.aki-game.net",
						"hw-pcdownload-qcloud.aki-game.net",
						"mirrors-package-mc.aki-game.net",
						"mirrors-package-mc.aki-game.com",
						"pcdownload-huoshan.aki-game.com",
						"download.kurogames.net",
						"download.kurogames.com",
					},
				},
			},
		},
		{
			ID:   "hsr-global",
			Name: "崩坏星穹铁道国际服",
			// 只有 HoYoPlay（Epic）版本，没有上架 Steam，所以不填 SteamAppID。
			Enabled: true,
			Note:    "HoYoverse 国际服（HoYoPlay 启动器）：版本检测、hoyoverse 全域与第三方登录授权走代理，补丁 CDN（starrails.com）固定直连。",
			Features: []GameFeature{
				{
					// 版本检测走代理：HoYoPlay 先向 hyp-connect 问分支与包信息
					// （tag / diff_tags / 清单地址），拿到结果才去 CDN 下载。
					// 这些接口在 Akamai 上，国内 DNS 解析不稳、TLS 握手常超时，
					// 直连会卡在"检查更新"，交给上游反而稳定。
					ID:     "version",
					Name:   "版本检测",
					Action: ActionProxy,
					Hosts: []string{
						"sg-hyp-api.hoyoverse.com",
						"hyp-api.hoyoverse.com",
						"sg-public-data-api.hoyoverse.com",
						"sg-public-api-static.hoyoverse.com",
						"sg-hkrpg-api-static.hoyoverse.com",
						"sg-hkrpg-sdk-static.hoyoverse.com",
						"hkrpg-launcher-static.hoyoverse.com",
						"launcher-webstatic.hoyoverse.com",
						"webstatic-sea.hoyoverse.com",
					},
				},
				{
					ID:     "prelogin",
					Name:   "登录前全部请求",
					Action: ActionProxy,
					Hosts: []string{
						"*.hoyoverse.com",
					},
				},
				{
					// 登录授权：hoyoverse 通配只覆盖自家账号页，跳转到 Google / Apple /
					// Facebook / X 完成授权的这一段不在里面，需要单独走代理。
					ID:     AuthFeatureID,
					Name:   "第三方登录授权",
					Action: ActionProxy,
					Hosts:  append([]string(nil), oauthHosts...),
				},
				{
					ID:     "download",
					Name:   "下载更新",
					Action: ActionDirect,
					Hosts: []string{
						// getGamePackages 返回的安装包与差异补丁都在这个域名下
						// （实测 autopatchos 解析到国内 CDN，直连 0.02s）。
						"*.starrails.com",
					},
				},
			},
		},
	}
}

// DefaultDNSPlugins returns the shipped non-game plugins.
//
// 「分路解析」默认关闭：它要占用 127.0.0.1:53 并拉起 dnscrypt-proxy，属于
// 用户明确开启才生效的东西。域名清单（features[].hosts）由界面按所选 DoH
// 端点自动生成，这里只留一个空壳。
func DefaultDNSPlugins() []GameProfile {
	return []GameProfile{
		{
			ID:      DNSPluginID,
			Kind:    GameKindDNS,
			Name:    "分路解析",
			Enabled: false,
			Note:    "国内域名走国内 DoH，分路清单里的域名走远端 DoH（可选经上游代理）。",
			Features: []GameFeature{
				{
					ID:     DNSProxyFeatureID,
					Name:   "远端 DoH 经代理",
					Action: ActionProxy,
					Hosts:  []string{},
				},
			},
		},
	}
}

// DefaultSwitcherPlugin 是账号快速切换插件：settings 由界面读写，核心只负责
// 原样保存；它没有域名规则，features 留空。
func DefaultSwitcherPlugin() GameProfile {
	return GameProfile{
		ID:       SwitcherPluginID,
		Kind:     "switcher",
		Name:     "快速切换",
		Enabled:  true,
		Note:     "读取 Steam 已记住的账号，带头像切换登录，并可附加 -dev / -websocket / -multi 参数启动。",
		Settings: json.RawMessage(`{"steamPath":"","args":{"dev":false,"websocket":false,"multi":false}}`),
		Features: []GameFeature{},
	}
}

// HotspotKind 是「链式热点」的类型：它不按域名匹配，而是把系统「移动热点」
// 网卡上的流量接到本程序（见 hotspot.go）。features 留空，配置全在 settings 里。
const HotspotKind = "hotspot"

// DefaultHotspotPlugin 是链式热点插件的定义，当前已下线。
//
// 实测系统热点上的客户端流量没有进入被接管的网卡，插件无法可靠工作，
// 因此从默认清单里移除，并由 plugins.go 的 hiddenPluginIDs 过滤旧文件。
// 实现代码原样保留，日后要恢复只需撤销这两处改动。
//
// 热点由 Windows 提供（设置 → 网络和 Internet → 移动热点），本程序只负责
// 接管。默认分路模式：热点客户端先经过本程序，再按规则决定走上游还是直连。
// 切成 global 就变成"全局热点"——所有流量一律进上游，不看规则。
func DefaultHotspotPlugin() GameProfile {
	return GameProfile{
		ID:      HotspotPluginID,
		Kind:    HotspotKind,
		Name:    "链式热点",
		Enabled: true,
		Note:    "接管 Windows「移动热点」的流量：分路模式按规则走，全局模式一律走上游。热点本身由系统托管，关掉程序不影响设备联网。",
		Settings: json.RawMessage(
			`{"mode":"split","autoStart":false}`),
		Features: []GameFeature{},
	}
}

// CloudSaveKind 是「云存档+」的类型：它不碰网络流量，而是在本机管一个
// Ludonimbus 实例——非 Steam 游戏 / 模拟器 / 民间移植版的存档，启动前从
// 自己的云盘拉下来、退出后传上去。页面在 app/sbs/pages_cloudsave.py。
const CloudSaveKind = "cloudsave"

// CloudSavePluginID 是内置云存档插件的 id。
const CloudSavePluginID = "ludonimbus"

// DefaultCloudSavePlugin 是内置的「云存档+」插件。
//
// 引擎（Ludonimbus 的 core）编在发行包里，不需要 installPath，也没有常驻
// 进程可自启：同步由 Steam 快捷方式调 ludonimbus-run 完成，设置留空即可。
func DefaultCloudSavePlugin() GameProfile {
	return GameProfile{
		ID:       CloudSavePluginID,
		Kind:     CloudSaveKind,
		Name:     "云存档+",
		Enabled:  true,
		Note:     "把非 Steam 游戏、模拟器、民间移植版的存档同步到你自己的云盘：启动前拉取、退出后上传，每个版本都留档。",
		Settings: json.RawMessage(`{}`),
		Features: []GameFeature{},
	}
}

// DefaultPlugins is everything that ships in plugins/: games first, then the
// other plugin kinds, so the sidebar can group them by kind.
func DefaultPlugins() []GameProfile {
	out := DefaultGames()
	out = append(out, DefaultDNSPlugins()...)
	out = append(out, DefaultSwitcherPlugin())
	// 链式热点已下线：不再播种（见 plugins.go 的 hiddenPluginIDs）。
	return append(out, DefaultCloudSavePlugin())
}

// cleanGames trims and de-duplicates host lists so hand-edited configs stay
// usable. Feature order and names are kept as-is; only unknown empty entries
// are dropped.
func cleanGames(games []GameProfile) []GameProfile {
	out := make([]GameProfile, 0, len(games))
	for _, g := range games {
		g.ID = strings.TrimSpace(g.ID)
		g.Kind = strings.ToLower(strings.TrimSpace(g.Kind))
		if g.Kind == "" {
			g.Kind = GameKindGame
		}
		g.Name = strings.TrimSpace(g.Name)
		g.Note = strings.TrimSpace(g.Note)
		// 负数/垃圾值按"没有 Steam 版"处理，免得界面显示出一个不存在的 AppID。
		if g.SteamAppID < 0 {
			g.SteamAppID = 0
		}
		if g.ID == "" || g.Name == "" {
			continue
		}
		feats := make([]GameFeature, 0, len(g.Features))
		for _, f := range g.Features {
			f.ID = strings.TrimSpace(f.ID)
			f.Action = strings.ToLower(strings.TrimSpace(f.Action))
			if f.Action != ActionDirect {
				f.Action = ActionProxy
			}
			if f.Name == "" {
				switch f.ID {
				case "prelogin":
					f.Name = "登录前全部请求"
				case "download":
					f.Name = "下载更新（直连）"
				case "update":
					f.Name = "更新检测"
				case "version":
					f.Name = "版本检测"
				case "login":
					f.Name = "登录"
				case AuthFeatureID:
					f.Name = "第三方登录授权"
				}
			}
			if f.ID == "" || f.Name == "" {
				continue
			}
			seen := make(map[string]bool, len(f.Hosts))
			hosts := make([]string, 0, len(f.Hosts))
			for _, h := range f.Hosts {
				h = strings.ToLower(strings.TrimSpace(h))
				h = strings.TrimPrefix(h, "http://")
				h = strings.TrimPrefix(h, "https://")
				h = strings.TrimSuffix(h, "/")
				if h == "" || seen[h] {
					continue
				}
				seen[h] = true
				hosts = append(hosts, h)
			}
			f.Hosts = hosts
			feats = append(feats, f)
		}
		g.Features = feats
		out = append(out, g)
	}
	return out
}

// upgradeGames migrates older profiles to the current catalogue.
//
// 三个来源都会走到这里：第一代只有 update/login 的配置、清单版本过期的配置、
// 以及用户改过域名的配置。规则是：
//   - 开关状态按 game/feature 对应关系继承（旧的 update/login 任一开启即视为
//     开启 prelogin）；
//   - 域名取"默认 ∪ 旧清单"，保证新增的内置域名（例如 *.aki-game2.net）一定
//     到位，同时用户自己加的域名不会丢；
//   - 默认清单里没有的自定义游戏原样保留。
func upgradeGames(games []GameProfile, version int) []GameProfile {
	if version >= gamesCatalogVersion {
		return games
	}
	defaults := DefaultGames()
	byID := make(map[string]GameProfile, len(defaults))
	for _, g := range defaults {
		byID[g.ID] = g
	}

	stored := make(map[string]GameProfile, len(games))
	for _, g := range games {
		stored[g.ID] = g
	}

	out := make([]GameProfile, 0, len(defaults)+len(games))
	for _, d := range defaults {
		old, ok := stored[d.ID]
		if !ok {
			out = append(out, d)
			continue
		}
		on := false
		extra := make([]string, 0, 8)
		for _, f := range old.Features {
			switch f.ID {
			case "update", "login":
				extra = append(extra, f.Hosts...)
				if f.Enabled {
					on = true
				}
			case "prelogin":
				extra = append(extra, f.Hosts...)
				if f.Enabled {
					on = true
				}
			}
		}
		for i := range d.Features {
			if d.Features[i].IsDirect() {
				continue
			}
			d.Features[i].Enabled = on
			// 老配置里的域名只补进 prelogin：它是"登录前全部请求"的兜底清单，
			// 后续细分出来的功能（如崩铁的版本检测）用默认域名即可，免得同一
			// 批域名在每个功能里重复出现。
			if d.Features[i].ID == "prelogin" {
				d.Features[i].Hosts = append(d.Features[i].Hosts, extra...)
			}
		}
		// 插件级总开关与旧的 prelogin 开关保持一致，升级不会让加速"悄悄打开/关掉"。
		d.Enabled = on
		d.Source = old.Source
		// 用户自己填过 Steam AppID 就以他的为准（可能玩的是别的区服版本）。
		if old.SteamAppID > 0 {
			d.SteamAppID = old.SteamAppID
		}
		// 保留旧配置里用户自建的直连域名
		for _, f := range old.Features {
			if !f.IsDirect() {
				continue
			}
			for i := range d.Features {
				if d.Features[i].IsDirect() {
					d.Features[i].Hosts = append(d.Features[i].Hosts, f.Hosts...)
					break
				}
			}
		}
		out = append(out, d)
		delete(stored, d.ID)
	}
	for _, g := range games {
		if _, keep := stored[g.ID]; keep {
			out = append(out, g)
		}
	}
	return out
}

// GetGames returns a copy of the accelerator profiles.
func (c *Config) GetGames() []GameProfile {
	c.rulesMu.RLock()
	defer c.rulesMu.RUnlock()
	out := make([]GameProfile, len(c.Games))
	for i, g := range c.Games {
		out[i] = g
		out[i].Settings = append([]byte(nil), g.Settings...)
		out[i].Features = append([]GameFeature(nil), g.Features...)
		for j := range out[i].Features {
			out[i].Features[j].Hosts = append([]string(nil), g.Features[j].Hosts...)
		}
	}
	return out
}

// gameDecision resolves a host against the accelerator profiles. It is
// consulted after the user's own rules so an explicit override in the rule
// editor always wins.
//
// Direct features are matched first and unconditionally: the download CDN must
// stay off the proxy even when the player turns acceleration on, and even when
// the configured default action is "proxy".
//
// 名字沿用 gameDecision，但所有插件都参与匹配：分路解析插件把远端 DoH 端点
// 登记成 proxy 功能，这样 DoH 请求经核心转发时才能按上游走。
func (c *Config) gameDecision(host string) (Decision, bool) {
	c.rulesMu.RLock()
	defer c.rulesMu.RUnlock()
	for _, g := range c.Games {
		for _, f := range g.Features {
			if !f.IsDirect() || len(f.Hosts) == 0 {
				continue
			}
			if hostMatchesAny(f.Hosts, host) {
				return Decision{Action: ActionDirect, Rule: pluginRule(g, f)}, true
			}
		}
	}
	for _, g := range c.Games {
		if !g.Enabled {
			continue
		}
		for _, f := range g.Features {
			if f.IsDirect() || !f.Enabled || len(f.Hosts) == 0 {
				continue
			}
			if hostMatchesAny(f.Hosts, host) {
				return Decision{Action: ActionProxy, Rule: pluginRule(g, f)}, true
			}
		}
	}
	return Decision{}, false
}

// pluginRule 是命中规则的名字，界面上按它统计每个功能的命中次数。
// 游戏插件沿用 "game:" 前缀（旧版流量表里已有这些名字），其它类型统一用
// "plugin:"，避免两套语义混在一起。
func pluginRule(g GameProfile, f GameFeature) string {
	prefix := "plugin:"
	if g.IsGame() {
		prefix = "game:"
	}
	return prefix + g.ID + ":" + f.ID
}
