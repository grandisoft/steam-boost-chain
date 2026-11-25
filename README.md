# Steam Boost Chain

监视 Steam 客户端的网页加载行为，把**网页/商店/社区流量**送到你设定的代理，同时让**游戏下载与 CDN 保持直连**。Go 写的跨平台核心 + Windows 原生桌面界面（PySide6）+ SteamOS 启动器。

**下载**：[v1.0.0-beta-1](https://gitlab.com/wknet1988/steam-boost-chain/-/releases) —— Windows x64 免安装包 / SteamOS tar.gz。

![游戏加速](assets/screenshots/plugins.png)

游戏加速按插件组织：每个游戏一张卡片，封面下是该游戏的加速开关；点开后在下方展开设置项，改完保存即写入插件文件。

![AI 生成插件](assets/screenshots/ai-plugin.png)

没有现成插件时可用 AI 生成：Easy 模式不需要接口，填游戏名就能拿到一份加速模板和可复制的提示语，把在线 AI 回复的 JSON 粘回导入框即可；Pro 模式直接调用你配置的 OpenAI 兼容接口。

## 它解决什么问题

Steam 客户端里混杂了两类流量：

| 类别 | 典型域名 | 走向 |
|---|---|---|
| 网页 UI / 商店 / 社区 / 登录 / API | `store.steampowered.com`、`steamcommunity.com`、`*.steamstatic.com`、`help.steampowered.com` | **走代理** |
| 游戏下载 / 内容分发 | `*.steamcontent.com`、`*.steamserver.net`、`*.cs.steampowered.com`、`media.steampowered.com` | **直连** |
| 未知域名 | 任意 | **默认直连** |
| Steam P2P / CM 连接 | 非 HTTP 的 TCP/UDP | 完全不经过本程序 |

三条防线保证下载不受影响：

1. 规则引擎先按域名判定，下载域名返回 `direct`；
2. 未命中任何规则时默认 `direct`；
3. 启动器把下载域名写进系统绕过列表 / `NO_PROXY`，流量根本不会到本程序。

## 目录结构

```
steam-boost-chain-core    跨平台核心（Go）：本地 HTTP 代理 + CONNECT 隧道 + 规则引擎
steam-boost-chain.exe     Windows 原生界面（PySide6），_internal/ 是同目录的运行时
steam-boost-chain         SteamOS 启动器（Go），内含网页面板
config.json             配置与路由规则
ai.json                 AI 接口设置（地址 / 模型 / Key，只给界面用，不是插件）
plugins/                插件目录，一个 JSON = 一款游戏 / 一个插件
covers/                 可选：放 <插件 id>.jpg 作游戏卡片封面（16:9）
dns-split/              分路解析生成的文件（生成的 toml、名单、转发规则、日志）
windivert/              链式热点的流量接管驱动（WinDivert.dll + WinDivert64.sys，按需下载）
cloudsave/              云存档+ 的引擎（bin/ludonimbus-bridge.exe、ludonimbus-run.exe）与数据（data/）
install-steamos.sh      SteamOS 安装脚本
```

源码树里还有两块跟云存档+ 有关：`third_party/ludonimbus/` 是上游引擎源码（只读，
更新用 `tools/update-ludonimbus.sh`），`tools/ludonimbus-bridge/` 是我们写的 JSON
桥（独立 Rust workspace，path 依赖上游 `crates/core`）。

界面层在 `app/`：`sbs/context.py` 负责核心进程与配置，`sbs/pages_*.py` 是各页面
（`pages_plugins.py` 是插件页、`pages_dns.py` 是分路解析页、`pages_cloudsave.py` 是
云存档+ 页，侧栏的「插件」分组由 `window.py` 生成、分类文案在 `sbs/plugin_kinds.py`），
`sbs/dns_split.py` 生成 dnscrypt-proxy 的配置并托管两个实例，`sbs/ludonimbus.py` 封装的
是随包发布的同步引擎（调 `cloudsave/bin/ludonimbus-bridge.exe`，解析它输出的 JSON），
`sbs/ai_assist.py` 负责调用 AI
接口并清洗生成出来的插件，`sbs/covers.py` 给游戏卡片找封面（没有就按名字画一张占位图），
`sbs/sysproxy.py` / `sbs/steamops.py` 处理注册表、`steamwebhelper` 与进程枚举。
插件加载在核心侧：`internal/core/plugins.go`。

## 快速开始

### Windows x64

1. 解压 `SteamBoostChain-win64.zip` 到任意目录（建议不要放在 `C:\Program Files`）。
   - HTTP：`"http://127.0.0.1:7890"`
   - 带认证：`"http://user:pass@127.0.0.1:7890"`
   - 留空 `""` 表示不设上游（只监视，全部直连）。
3. 双击 `steam-boost-chain.exe`。它会启动核心、接管系统代理，Steam 已在运行时不会粗暴地再拉一次，而是在窗口里提示「刷新网页进程」；退出时自动恢复原代理。
4. 窗口左侧六个页面就是全部功能，设置与规则都可以在界面里改，不必手改配置文件。程序常驻托盘，双击图标唤回窗口。

### SteamOS / Linux

```bash
tar xzf SteamBoostChain-steamos.tar.gz
cd SteamBoostChain-steamos
./install-steamos.sh
# 编辑 ~/.local/share/steambooster/config.json 填写 upstream
~/.local/bin/steam-boost-chain
```

游戏模式：在桌面模式把 `Steam Boost Chain` 添加为「非 Steam 游戏」，之后即可从游戏模式启动。GUI 同样在 <http://127.0.0.1:18890/>，会优先用系统 Chrome/Chromium 的应用窗口模式打开。

## 桌面界面（Windows）

Windows 版是原生 Qt（PySide6）窗口，不再是浏览器套壳，也不再占用 18890 端口。左侧是导航：总览 / 流量监视 / **插件**（分组）/ 代理设置 / 规则管理 / 关于。

- **总览**：核心状态、系统代理、上游代理、运行时长，加上累计请求 / 中转 / 直连 / 累计流量四块看板；下面是快捷操作与代理链路说明；
- **流量监视**：实时表格（每秒刷新），显示走向（PROXY / DIRECT / BLOCK）、域名、请求、状态、流量、耗时与命中规则，可按走向过滤；
- **插件**（分组）：一个插件分类一个入口，内置「游戏加速」「快速切换」「链式热点」「云存档+」与「分路解析」五项——游戏加速是一款游戏一个插件（内置鸣潮国际服 / 崩坏星穹铁道国际服），勾选后把**登录成功之前**的全部请求（启动器、公告、版本索引、SDK、账号、网关）交给代理，**下载与更新固定直连**；两款游戏还各有一条「第三方登录授权」——登录页上点 Google / Apple / Facebook / X 完成 OAuth 时跳的是这些外部域名，不在厂商通配里，不单独登记就会按"未知域名直连"处理，表现为授权页一直转圈；星穹铁道另有一个独立的「版本检测」条目（HoYoPlay 的 hyp-connect 接口，域名在 Akamai 上，直连常超时）也归在代理这一侧；插件来自 `plugins/*.json`，加新游戏不用改代码，扫描到新分类时侧栏会自动多出一个入口；快速切换、链式热点与云存档+见下文专章；分路解析是 DNS 分流，同样有专章；
- **代理设置**：协议下拉 + 地址 + 端口三段式，监听模式、未知域名走向、开机自启、托盘与关闭窗口行为，保存即生效并写回 `config.json`；
- **规则管理**：直接编辑路由规则 JSON 与绕过列表，保存后热更新，无需重启；
- **关于**：版本、运行平台、监听地址与运行时长，附同作者推荐与赞助入口。

侧栏顶端是 Valve 官方 Steam 徽标 + 「BOOST CHAIN」，底部显示核心状态、运行时长与版本号。托盘常驻，双击图标即可唤回窗口。

**版本号**：主版本固定 `1.0.0`，出包用「通道 + 序号」区分（如 `v1.0.0-beta-1`）。通道存在 `app/sbs/paths.py` 的 `APP_CHANNEL`（`alpha` / `beta`），序号存在 `APP_ALPHA`，`build.sh` 构建前自动 +1；重出同一个包时用 `SBC_ALPHA=<n> ./build.sh` 指定序号。SteamOS 启动器与核心的版本串由同一组值注入（`-ldflags -X main.channel / main.buildSerial`）。

**为什么换掉浏览器界面**：旧版把页面跑在独立的 Chromium 应用窗口里，冷启动慢、常驻内存几百 MB，每次刷新都要重建整页 DOM。现在页面是原生控件，流量表由 `QAbstractTableModel` 增量刷新，轮询只在窗口可见时进行——缩到托盘后几乎不占 CPU。

**SteamOS / Linux** 仍使用 Go 启动器，界面是内嵌网页面板（<http://127.0.0.1:18890/>），因为它不需要额外运行时，解压即用。

**关于页**里的「顺手推荐」指向同作者的 [SteamPatchLibrary](https://gitlab.com/wknet1988/steampatchlibrary)（Steam 游戏补丁下载与安装管理器）。「赞助支持」保留支付宝 / 微信收款码（打包在程序里，不联网加载）与 PayPal 链接，纯自愿，不影响任何功能。

**Steam 已经开着的情况**：在已运行的 Steam 上执行 `steam.exe` 只会激活旧实例，旧的 `steamwebhelper` 不会重新读取代理设置，看起来就像"代理无效"。此时总览页会显示醒目提示，提供两个选择：

1. **刷新网页进程（推荐）**：只重启 Steam 的 CEF 网页渲染进程（`steamwebhelper.exe`），Steam 主程序会自动把它们拉起来。**不用重启 Steam、不用重新登录、正在玩的游戏不受影响**。同时会广播 `WM_SETTINGCHANGE` 让已运行进程重读系统代理。实测结束 9 个网页进程后 Steam 主程序 PID 不变、网页进程自动重生。
2. **完全重启 Steam**：若刷新后代理仍不生效，再按此按钮结束整个 Steam 客户端并重启。

游戏下载/CDN 流量始终直连，不受这两种操作影响。若刷新后流量监视页仍无 PROXY 记录，需完全重启 Steam 一次。

**静默启动**：Windows 版是窗口程序，双击不会弹控制台；所有输出写入 `logs/launcher.log`，核心的 stdout 在 `logs/core-stdout.log`。排错时可从命令行运行 `steam-boost-chain.exe --verbose`。SteamOS 版用 `-cli -verbose`。

**开机自启**：在代理设置里勾选「开机自动启动」即可。Windows 写入当前用户的 `Run` 注册表项，SteamOS/Linux 写入 `~/.config/autostart/steam-boost-chain.desktop`。开机启动后不弹窗、不自动拉起 Steam，只静默运行并常驻托盘。

**关闭窗口行为**：可选「退出程序」或「最小化到托盘，程序继续运行」。退出时会恢复系统代理并结束由本程序启动的 Steam。

核心自带的精简面板仍在 <http://127.0.0.1:18889/>。访问日志写入 `logs/access-YYYY-MM-DD.log`。

### 启动器参数

Windows 原生界面：

| 参数 | 作用 |
|---|---|
| 无参数 | 正常启动，显示主窗口 |
| `-autostart` | 开机自启模式：静默启动到托盘，不显示窗口 |
| `--no-system-proxy` | 不修改系统代理，只靠环境变量 |
| `--verbose` | 日志同时输出到控制台 |
| `--screenshot <路径>` | 渲染界面并截图后退出（自检用） |

SteamOS / Linux 的 Go 启动器：

| 参数 | 作用 |
|---|---|
| `-cli` | 不打开网页界面，退回命令行 |
| `-verbose` | 同时把日志输出到控制台 |
| `-autostart` | 开机自启模式：静默运行、不弹窗、不自动启动 Steam |
| `-no-steam` | 只运行代理，不启动 Steam |
| `-no-system-proxy` | 不修改系统代理 |
| `-keep-proxy` | 退出时保留系统代理设置 |
| `-steam <path>` | 手动指定 Steam 客户端路径 |
| `-install-ca` | 安装本地 CA（MITM 模式需要） |
| `-dry-run` | 仅打印配置，不做任何更改 |

## 配置说明

| 字段 | 含义 |
|---|---|
| `listen` | 本地代理监听地址，Steam 的系统代理填 `http://127.0.0.1:18888` |
| `controlListen` | 核心监视面板地址 |
| `guiListen` | SteamOS 网页面板地址（Windows 原生界面不使用） |
| `upstream` | 上游代理完整 URL（与下面三段式二选一，程序会自动同步） |
| `proxyProtocol` / `proxyHost` / `proxyPort` | 上游代理三段式配置，GUI 使用此形式 |
| `autostart` | 是否开机自启 |
| `minimizeToTray` | 是否启用系统托盘图标 |
| `closeAction` | 关闭 GUI 窗口后的行为：`exit` 或 `tray` |
| `mode` | `auto`（默认）、`tunnel`、`mitm`，见下文 |
| `defaultAction` | 未命中规则时的走向，默认 `direct` |
| `rules[]` | 按顺序匹配，第一条命中即生效；`action` 为 `proxy` / `direct` / `block` |
| `rules[].hosts` | 精确域名或 `*.example.com` 通配 |
| `rules[].paths` | 路径前缀，仅 MITM 模式下可见（HTTPS 隧道里看不到路径） |
| `rules[].ports` | 可选端口限制 |
| `bypass` | 写入系统代理绕过列表与 `NO_PROXY` 的域名 |
| `games[].id` / `name` | 插件条目，如 `wuwa-global` / 鸣潮国际服；**加载时以 `plugins/*.json` 为准**，这里是镜像 |
| `games[].kind` | 插件类型，目前只有 `game`（登录前请求代理 + 下载直连） |
| `games[].enabled` | 插件总开关；关掉后该插件的代理规则全部失效（直连规则仍生效） |
| `games[].source` | 插件文件名，由核心回填，只用于界面展示 |
| `games[].features[]` | 该游戏的功能：`prelogin`（登录前全部请求，走代理）、`download`（下载更新，固定直连） |
| `games[].features[].action` | `proxy` 或 `direct`；`direct` 的功能先于 `proxy` 判定，且不受开关影响 |
| `games[].features[].enabled` | 是否把该功能的域名交给上游代理（`direct` 功能忽略此项） |
| `games[].features[].hosts` | 该功能对应的域名，支持 `*.example.com`，可自行增删 |
| `gamesVersion` | 内置插件清单版本；升级包里的新域名靠它自动补齐，界面保存后即视为最新 |
| `pluginsDir` | 只读字段，插件目录的绝对路径（供界面「打开插件目录」使用） |

增加规则示例：让某个站点也走代理，在 `rules` 数组最前面加：

```json
{"name": "my-site", "action": "proxy", "hosts": ["example.com", "*.example.com"]}
```

## 插件（游戏加速）

侧栏「插件」是**一个分组**，里面按插件分类列入口——目前有「游戏加速」和「分路解析」两项，一类插件一个入口、一页只显示该类的插件。**一款游戏就是一个插件**。所有游戏加速类插件共用同一套引擎——登录成功之前的全部请求走代理、下载与更新固定直连——插件文件里只描述「哪些域名属于哪一类请求」，所以加一款新游戏既不用改代码，也不用重新编译。

内置两款：**鸣潮国际服**（Kuro Games）和 **崩坏星穹铁道国际服**（HoYoverse / HoYoPlay）。条目按各游戏实际链路划分：

| 条目 | 走向 | 覆盖的请求 |
|---|---|---|
| 登录前全部请求 | 代理（可开关） | 启动器与公告、SDK 握手、账号与登录接口、网关分配——整个厂商域名族 |
| 版本检测（仅星穹铁道） | 代理（可开关） | HoYoPlay 的 hyp-connect 接口：版本分支、差异标签与包信息，如 `sg-hyp-api.hoyoverse.com` |
| 下载更新 / 下载更新与版本检测 | **直连（始终生效）** | 资源包与差异补丁 CDN，如 `*.starrails.com`、`aki-config-*.aki-game.net`、`cdn-*-hw-mc.aki-game.net`、`hw-pcdownload-*.aki-game.net` |

预置的代理域名按厂商整体覆盖：星穹铁道用 `*.hoyoverse.com`，鸣潮用 `*.kurogames.com`、`*.kurogame.net`、`*.aki-game.net`、`*.aki-game2.net` 等；直连域名单独列出并**先于代理判定**，所以宽泛的通配符永远不会把几十 GB 的补丁拉进代理。

**这么划分的原因**：真正让人卡在「启动器转圈、更新检查失败、登录提示网络异常」的，是登录前那一连串小请求——它们散落在多个子域上，逐个枚举必然会漏。相比之下补丁下载动辄十几 GB，走代理又慢又费流量；游戏内对战走 UDP/TCP 长连接，本来就不过 HTTP 代理。所以登录前全走代理、下载全走直连。

**鸣潮的版本检测为什么算直连**：鸣潮启动器会依次向 8 个 `aki-config-*` 域名要版本索引，再从 `cdn-*-hw-mc` 拉内容清单，每个域名只等 3 秒就换下一个。这些是厂商自建的国内 CDN 前置服务，直连 0.2~1.8 秒；一旦塞进上游代理，就要和启动器同时开的十几个连接一起排队（并发时单次要 3~10 秒），客户端等不到响应便判定失败、换下一个域名——界面就停在「检查更新」。把它们划到直连后，这段探测从"每个卡满 3 秒"降到 1 秒左右。同时核心拨号改成**多 IP 并发尝试**：这类域名常同时返回国内与海外节点，串行拨号一旦撞上远端节点就要干等好几秒。

**星穹铁道的版本检测为什么反而走代理**：它的版本信息由 `sg-hyp-api.hoyoverse.com` 上的 hyp-connect 接口给出（返回 `tag: 4.7.0`、`diff_tags` 和清单地址），这个域名落在 Akamai 上，国内 DNS 经常解析不出来、TLS 握手也会超时；而它拿到结果之后去下载的 `autopatchos.starrails.com` 反而是国内 CDN，直连 0.02 秒。所以同一件事在两款游戏里分法相反——判据是域名归属，不是规则不一致。顺带把 `download-oss.hoyoverse.com` 从直连清单里删掉了：实测它没有 A 记录，固定直连只会让请求必然失败，现在落回 `*.hoyoverse.com` 通配走代理。

### 插件文件

首次运行会把内置插件写到 `plugins/`（与 `config.json` 同级），可以直接拿来当模板：

```
plugins/
  hsr-global.json      ★ 崩坏星穹铁道国际服
  wuwa-global.json     ★ 鸣潮国际服
  dns-split.json       ★ 分路解析（kind = dns，设置也在这个文件里）
```

一个插件文件长这样：

```json
{
  "id": "zzz-global",
  "kind": "game",
  "name": "绝区零国际服",
  "note": "界面上显示的说明文字",
  "enabled": true,
  "features": [
    { "id": "prelogin", "name": "登录前全部请求", "action": "proxy", "enabled": true,
      "hosts": ["*.zenless.example.com"] },
    { "id": "download", "name": "下载更新", "action": "direct",
      "hosts": ["download.zenless.example.com"] }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `id` / `name` | 唯一标识与显示名；`id` 只允许小写字母、数字、`_`、`-`，同时是文件名 |
| `kind` | 插件类型：`game`（游戏加速）或 `dns`（分路解析）；省略时按 `game` 处理 |
| `enabled` | 插件总开关；省略视为启用 |
| `steamAppId` | **上架 Steam 的游戏才有**：Steam AppID（整数）。界面把它显示成 `Steam 3513350` 标签，展开卡片可改，也能用 `steam://rungameid/<AppID>` 直接启动、点「商店页」核对。没有 Steam 版就不要写这个字段（鸣潮国际服 `3513350`，崩铁国际服只有 HoYoPlay 版、没有），它只影响展示与启动，不参与路由 |
| `features[].action` | `proxy` 走上游代理，`direct` 固定直连（`direct` 始终生效，不受开关影响，防止补丁误走代理） |
| `features[].hosts` | 域名清单，支持 `*.example.com` 通配；分路解析会把远端 DoH 端点的域名与 IP 填在这里 |
| `settings` | 插件私有设置：`dns` 插件存分路解析参数，AI 生成的游戏插件在这里留 `ai` 标记（记录模型与加速方式，界面据此显示垃圾桶）。核心不解析、原样保存 |
| `catalog` | 内置插件专用：写这份文件时的清单版本。启动时若低于程序自带的版本，会补上新增的功能与域名、清掉已废弃的域名再写回——升级程序后不用删 `plugins/` 也能拿到新域名，自己加的域名和开关状态都保留 |

加一款游戏：

1. 在「插件」页点「打开插件目录」，复制一份内置插件并改名；
2. 改 `id` / `name` / `note` / 域名，保存；
3. 回到界面点「重新扫描」，卡片就出现了；
4. 勾选「登录前全部请求」，再点该卡片的「保存」。

插件多了以后，页面上还有两件趁手的工具：

- **游戏卡片**：插件页右栏是双列网格；每张卡是竖向矩形——上方显示完整 16:9 封面，下方游戏名、标签与操作按钮。默认收起，点封面、游戏名或右上角 `▸` 才展开设置：**卡片本身不动**（不放大、不换列），开关、Steam 行、功能清单、域名列表在它所在行的**下方另起一行**铺满两列，展开的那张卡描蓝边；一次只展开一张，点别的卡会自动收起上一张。
- **封面**：鸣潮国际服用 Steam 商店横幅图，崩铁国际服从 Epic 商店取图（它没有 Steam 版）；其它插件按名字生成一张渐变占位图。想换成自己的封面，把 16:9 图片命名为 `<插件 id>.jpg`（也支持 png/webp）放进程序目录的 `covers/` 即可，程序自带的图在 `assets/covers/`。
- **搜索框**（工具栏右侧）：输入名字、`id`、说明、Steam AppID 或任意域名即可实时筛选，命中数显示在下方的统计行里；清空恢复全部。
- **Steam 行**（每张卡片正文）：`Steam AppID` 输入框 + 「在 Steam 中启动」「商店页」两个按钮。填了 AppID 按钮才可用，清空并保存就把字段从插件文件里删掉；崩铁这类没有 Steam 版的游戏留空即可。
- **分享配置**（参考 SteamPatchLibrary）：每张游戏卡片右上角的白色 📤 生成一行 `SBC1.` 开头的混淆字符串（不是加密，只是别让域名明文出现在聊天框），点「复制到剪贴板」发给朋友；对方点搜索框旁的白色 📥 粘贴导入。支持一次粘贴多份、夹带说明文字；同一 id 的**域名取并集**，本机改过的名字、开关、备注和 Steam AppID 不会被覆盖，分享方新加的代理功能默认不启用。

注意事项：

- 界面上的开关与域名改动会**写回 `plugins/<id>.json`**；`config.json` 里的 `games` 只是镜像，加载时以插件目录为准。
- 删掉一个插件 = 删除对应文件 + 「重新扫描」；**功能类插件**（分路解析、快速切换、链式热点、云存档+）例外：文件缺失会在下次启动时自动补回，不想用请在界面上关掉开关，而不是删文件。游戏插件删了就保持删除。
- 插件文件写坏（JSON 语法错误）只会跳过那一个，其它插件照常加载。
- 只对**走系统代理**的进程生效。启动器若自带网络设置（部分版本有「使用系统代理 / 直连」选项），需要在启动器里选择走系统代理，否则它的请求根本不经过这里。
- 没有配置上游代理时，勾选不会生效，请求会自动回退为直连（规则显示 `no-upstream`）。
- 这些域名只影响路由，不改 hosts、不改游戏文件，也不会影响账号所在区服。

### 用 AI 生成插件

「游戏加速」页顶部的 **AI生成插件** 卡片带一个机器人图标，和游戏卡片一样默认收起：点图标 / 名称或右上角 `▸/▾` 展开设置；卡片里有 Easy / Pro 两个开关式模式。

#### Easy（默认，不需要 API Key）

1. 填游戏名（建议带服务器，如「原神国际服」「妮姬 日服」），厂商可选；卡片立刻按**默认加速方式**生成一份插件骨架和一段 AI 提示语，显示在两个文本域里；
2. 点「复制提示语」，粘到任意在线 AI（网页版 ChatGPT / DeepSeek / Kimi 等）；
3. 把它的 JSON 回复整段粘回「插件 JSON」框（带 ```json 代码块也能识别），点「导入并写入插件」，插件目录多一份文件、列表里立刻多一张卡片。

默认加速方式是**登录前请求（代理）+ 登录授权（代理）+ 版本检测（代理）+ 下载更新（直连）**；游戏内联机和下载代理这两项默认不写，需要时可在导入后的卡片里自己加。改游戏名 / 厂商只会更新提示语，不会盖掉你已经粘进去的 JSON；想重出模板点「重新生成模板」。整个过程本机不联网、不消耗任何额度。

#### Pro（直接调用接口）

配置好 OpenAI 兼容接口后，填游戏名、勾选加速方式，点「生成并写入插件」即可，不用手动复制粘贴。

| 输入 | 说明 |
|---|---|
| 服务商 / 模型 / 接口地址 | 任何 OpenAI 兼容的 `/chat/completions`。内置 OpenAI、DeepSeek、通义千问（DashScope 兼容模式）、Kimi、硅基流动、本地 Ollama 预设，也可以手填 |
| API Key | 「测试连接」走 `GET /models`，只验地址与 Key，不消耗生成额度；本地 Ollama 可留空 |
| 网络 | 自动（先直连，失败再经本机核心）、只走直连、只走本机代理。OpenAI 这类接口用自动或代理 |
| 游戏名 / 厂商 | 名字越具体越准；厂商可以不填 |
| 加速方式（复选） | 登录前请求（代理）、登录授权（代理，Google / Apple / Facebook / X 等第三方 OAuth 与人机校验）、版本检测（代理）、游戏内联机（代理）、下载更新（代理）、下载更新（**直连**）。两种下载方式**互斥**，勾一个会自动取消另一个：默认直连，只有直连完全拉不动时才换成走代理。只勾需要的几项，模型也只输出这几项；某项找不到可靠域名就跳过，不会硬凑 |

Pro 的设置存在程序目录的 `ai.json`（与 `config.json` 同级，不会被当成插件加载；Easy 模式不读写这个文件）。**API Key 是明文保存**，只适合放本机，换机器时不要连这个文件一起拷贝。

模型只负责「猜域名」，落盘前还会过一道校验：`id` 合法化（纯中文名用名字的短哈希，重跑仍是同一个 id）、域名小写去重、去掉协议 / 路径 / 端口、非法主机名丢弃、与下载清单重复的域名按直连处理。生成结果会列出每类多少条域名、模型做了哪些调整；写成插件后仍可在下面的卡片里改开关和域名。

如果这款游戏在 Steam 上架且模型确信 AppID，它会额外输出 `steamAppId`（鸣潮国际服 `3513350`），卡片上就多一个 `Steam 3513350` 标签和启动按钮；不确定时模型不会写，你也可以在卡片里自己填或改成正确的——填错比不填更糟，生成结果里会提醒你先点「商店页」核对。

「刷新」会重新读取 `ai.json` 并让核心重扫插件目录——手改过插件文件或 `ai.json` 之后点它即可，不用重启程序（Easy 模式导入后也会自动重扫）。两种模式都遵循同一套落盘校验，同名插件默认不覆盖，会先弹确认框，避免把已经调好的域名盖掉。

AI 生成的插件会在文件里留一个标记（`settings.ai`，记录用的模型与勾选的加速方式），卡片右上角因此多一个**垃圾桶**按钮：点一下先弹确认框问「删除插件 xxx？」，确认后删掉 `plugins/<id>.json` 并自动重扫，卡片随即消失；点「取消」则原文件不动。手写或内置插件没有这个按钮——内置插件删了也会被内置清单重新播种，留着按钮只会误导。早期版本生成的插件靠 `note` 里的「AI 生成（…）」标记仍能识别出来。

快速上手：

- **Easy**：游戏名填「原神国际服」→ 复制提示语给在线 AI → 把回复粘回 JSON 框 → 点「导入并写入插件」→ 在卡片里核对域名并保存。
- **Pro**：选服务商、填 Key，点「测试连接」确认接口通 → 游戏名填「原神国际服」、厂商填 HoYoverse、勾上「登录前请求」「版本检测」「下载更新（直连）」→ 点「生成并写入插件」→ 在卡片里核对域名并保存。

**域名仍然可能不准**：生成后建议去「流量监视」看实际命中的规则名（`game:<id>:<feature>`），缺的补进卡片、错的删掉再保存。AI 只写域名，不碰系统设置，也不会上传本机配置——请求里只有游戏名、厂商和你勾选的加速方式。

## 快速切换插件

侧栏「插件 → 快速切换」等效实现了「Steam账户快速切换」的做法，不保存也不读取密码：

- 自动读取 `<Steam>/config/loginusers.vdf` 里已记住登录的账号，按最近登录排序；
- 每个账号显示 Steam 本地头像缓存 `config/avatarcache/<SteamID64>.png|jpg` 与昵称 / 登录名（没缓存时按名字画占位头像）；
- 点「切换」：把目标账号设为 `MostRecent`、补上 `RememberPassword`，写注册表 `AutoLoginUser`，结束 Steam 进程后重新启动（`loginusers.vdf` 会先备份为 `.bak`）；
- 启动参数可勾选三个选项：**开发者模式 `-dev`、WebSocket `-websocket`、多实例 `-multi`**，按此顺序附加到 `steam.exe`，仍然带本机代理环境；
- steam.exe 路径默认从注册表 / 常见安装目录探测，也可以在插件里手填。

账号要出现在列表里，先在 Steam 里登录一次并勾「记住密码」；用 Steam 的「退出登录」会让记住的登录失效。

## 链式热点

![链式热点](assets/screenshots/hotspot.png)

侧栏「插件 → 链式热点」把 **Windows 自带的「移动热点」** 当成信道：你在系统设置里把热点开起来，手机、掌机、另一台电脑连上去，本程序接住热点上的流量，按规则转给上游代理。

热点本身不归本程序管——SSID、密码、开关全在系统「设置 → 网络和 Internet → 移动热点」里，关掉程序也不会把设备踢下线。插件页只做两件事：告诉你热点开没开，以及把接管的开关挂上去或摘下来。

两种模式：

| 模式 | 行为 |
|---|---|
| **分路热点**（默认） | 流量先经过本程序，按规则决定走上游还是直连——和 Steam 加速同一套规则，登录/商店走代理，下载与 CDN 保持直连 |
| **全局热点** | 所有流量直接发到上游代理，不做任何判断。适合上游本身就是全局节点的情况；下载也会走代理，流量会明显变大。**内网目标仍然直连**：热点设备访问 NAS、打印机、路由器管理页时，上游代理根本够不着这些地址 |

**怎么用**：点页面上的「打开移动热点」跳进系统设置把热点打开（也可以自己按 `Win+I` 去开），回到插件页，主按钮会从「打开移动热点」变成「开始接管」，点它即可。系统热点没开时点按钮只会跳去设置页，不会发接管请求——不带误导。

**状态是实时的**：页面每 4 秒问一次核心。核心查的是「有没有 `192.168.137.x` 的网卡」（ICS 给热点网段的固定地址），纯内存查询，几乎不花时间。你在系统设置里关掉热点后，接管会在 5 秒内自己收摊，并提示"系统热点已关闭，接管已停止"。

**改模式和接管都不需要重启**：每条新连接都会重新读一次模式。接管要装防火墙规则、开驱动，通常几秒，这段时间按钮变成「处理中」并禁用。

**怎么接住的**：热点客户端不读系统代理，包里只有 IP 和端口，所以在 IP 层接管——用 [WinDivert](https://github.com/basil00/WinDivert)（MIT）做用户态 NAT：新连接的目标被改写到热点网关的 `18899` 端口，原始目标记进 NAT 表；本程序在网关地址上接下这条连接，从 TLS ClientHello 的 SNI 或 HTTP 的 `Host` 还原域名，再查规则决定走向。回包时把源地址改回真实服务器，客户端全程无感，也不用装证书。

**准备两件事**：

1. **驱动**：首次使用在页面里点「下载驱动」，从 GitHub 拉 `WinDivert-2.2.2-A.zip`，解出 `WinDivert.dll` 与 `WinDivert64.sys` 放到程序目录的 `windivert/`。下载不了就手动放，页面会显示缺哪个文件。
2. **管理员权限**：加载驱动需要管理员。程序启动时 Windows 会弹一次 UAC，点「是」即可；界面和核心都会以同一管理员令牌运行。若看到 `WinDivertOpen 失败：Access is denied.`，说明是用旧版/非提权方式启动的，退出后重新打开程序即可。

防火墙的入站放行由程序自己加（Windows 防火墙里会多一条 `SteamBoostChain-Hotspot`，只放行 `18899` 的 TCP 入站），不需要手动点。少了这条规则，客户端会出现"连上了热点却打不开网页"——SYN 被静默丢掉。

**已知限制**：

- **只接管 TCP**。热点上的 UDP（QUIC/HTTP3、游戏联机）由 Windows ICS 直接放行，不走本程序。部分网站会优先走 QUIC，表现为"这个站点没走上游"，在客户端关掉 QUIC 或让浏览器回退到 TCP 即可。
- 只认 Windows 原生「移动热点」的 ICS 网段（`192.168.137.0/24`）；用第三方工具自建 DHCP/NAT 的热点不在支持范围。
- 系统热点开着但网卡一直拿不到 `192.168.137.x`（少见，通常是 ICS 服务异常），页面会一直显示「热点未开」——这时在系统设置里把移动热点关掉再开一次。
- 目前只在 Windows 上提供；SteamOS 侧建议直接用 `nftables` 的 TPROXY。

## 云存档+（Ludonimbus 引擎）

![云存档+](assets/screenshots/cloudsave.png)

Steam 云存档只认 Steam 商店里的游戏，模拟器、民间移植版（Ship of Harkinian、OpenGOAL……）、Epic / GOG / PC Game Pass 上买的游戏，存档只在本机躺着——重装、换机、更新模拟器就可能没了。[Ludonimbus](https://github.com/Shupian0510/Ludonimbus)（MIT）补上这块：**从 Steam 点「开始游戏」时先从你自己的云盘拉最新存档，退出后再传一份新版本，每一版都留档**。

**这里是源码级集成，不是装别人的应用**：它的 Rust 引擎源码收在 `third_party/ludonimbus/`（上游原样，一行没改），与本程序一起编译成两个可执行文件，随包发布：

| 文件 | 作用 |
|---|---|
| `cloudsave/bin/ludonimbus-bridge.exe` | 我们加的 JSON 命令桥（`tools/ludonimbus-bridge/`），界面通过它读状态、加游戏、同步、回滚 |
| `cloudsave/bin/ludonimbus-run.exe` | 上游的启动包装器，被写进 Steam 快捷方式：拉起游戏前拉存档，退出后传存档 |

所以用户**不需要另外安装 Ludonimbus**，也不用管它的托盘和更新。数据目录用 `LUDONIMBUS_HOME` 固定到 `cloudsave/data`，跟本程序放在一起，拷走整个目录就是完整备份。

| 本页能做的 | 说明 |
|---|---|
| 总览 | 托管游戏数、自动同步数、待上传、待处理冲突，以及当前云盘 |
| 每款游戏 | 「同步」立即跑一次；「历史」看每一版并回滚（回滚前会把当前存档先存一份） |
| 自动同步 | 行的「⋯」菜单里关掉后，这款游戏只在手动点「同步」时才动 |
| Steam 接管 | 把快捷方式的启动命令改成 `ludonimbus-run`（名字、图标、游玩时长都不变）；被 Steam 改回去时能「修复」 |
| 扫描添加 | Steam 非 Steam 快捷方式、Epic / GOG / Xbox 安装、RecompLauncher、模拟器存档 |
| 云盘 | 文件夹（NAS / U 盘 / OneDrive 同步目录）、WebDAV、S3 兼容存储 |

**第一次用**：先在「更换云盘」里连一个云盘（WebDAV / S3 会先测连接再保存）→ 「扫描本机」把游戏加进来 → 在游戏行的「⋯」里选「让 Steam 自动同步」。之后照常从 Steam 启动游戏即可。

**为什么改的是 Steam 快捷方式**：只有从 Steam 启动才能拿到「启动前 / 退出后」这两个时机，而 Steam 的入口就是 `shortcuts.vdf` 里的启动命令。上游做这件事已经很成熟（保留原名、图标、原始命令，支持还原与修复），这里直接复用它的实现。

**更新上游**：

```bash
tools/update-ludonimbus.sh          # 跟 main
tools/update-ludonimbus.sh v0.6.0   # 跟某个 tag
```

脚本按路径整目录覆盖（`crates/`、`adapters/`、`app/src-tauri/`、`Cargo.toml` 等），我们的桥在 `tools/ludonimbus-bridge/` 不受影响，所以不会有合并冲突。只同步构建引擎需要的路径，website 与 Tauri 前端不进仓库。

**已知限制**：

- 只在 Windows 上可用（引擎依赖 Windows 凭据管理器与原生对话框，上游本身也只支持 Windows 10/11 x64）。
- 只接管**从 Steam 启动**的游戏。直接双击 exe 不触发同步，这种情况用页面上的「同步」手动补。
- 界面里能连的云盘是文件夹 / WebDAV / S3。Google Drive、百度网盘、夸克需要浏览器 OAuth 或额外的 OpenList 服务，目前没搬进界面（引擎里有，后续可补）。
- 第一次编译需要 Rust 工具链；发行包已经带好产物，最终用户不需要装 Rust。

## 分路解析（DNS 分流）

侧栏「插件 → 分路解析」把 [dnscrypt-proxy](https://github.com/DNSCrypt/dnscrypt-proxy) 集成进来，做成一个**按域名分流**的本地 DNS：国内域名照常用国内 DoH 解析，分路清单里的域名走远端 DoH，必要时再经上游代理。程序和设置都在界面里，不用再手改 toml。

**为什么要两个实例**：dnscrypt-proxy 没有"按域名选 DoH 服务器"的能力——`forwarding_rules` 只能把域名转发到某个**地址**，而远端 DoH 本身要翻墙。所以这里起两个实例，远端实例自己就是一个监听在 `127.0.0.1:5354` 的普通 DNS 服务器，正好给主实例当"上游"：

```
系统 DNS ──▶ 主实例 127.0.0.1:53        只挂国内 DoH（阿里 / 腾讯）
              │
              └─ forwarding_rules ──▶ 远端实例 127.0.0.1:5354    只挂远端 DoH
                                         │
                                         └─ http_proxy ──▶ 本机核心 127.0.0.1:18888
                                                              └─ 规则：远端 DoH 走上游
```

| 配置 | 说明 |
|---|---|
| 程序 | `dnscrypt-proxy.exe` 路径；留空会自动找 `程序目录/dns-split/dnscrypt-proxy/`、`程序目录/dnscrypt-proxy/`、OneDrive 里的常见位置和 PATH。没有程序时点「下载安装」：从 GitHub 取最新的 Windows 版压缩包，装进 `<程序目录>/dns-split/dnscrypt-proxy/`（exe + `public-resolvers.md`），装完自动把路径填好 |
| 主监听 | 默认 `127.0.0.1:53`，**系统 DNS 要指到这里**；被占用时界面会直接报出来 |
| 远端监听 | 默认 `127.0.0.1:5354`，只服务主实例，不对外 |
| 国内 DoH | 默认 `alidns-doh` + `dnspod`，名字取自 dnscrypt-proxy 的 `public-resolvers.md` |
| 远端 DoH | 默认 `cloudflare` + `google`，另附 `quad9-doh-ip4-port443-nofilter-pri` |
| DNS over proxy | 打开后远端实例的 DoH 经本机核心转发，国内那一半完全不经代理 |
| 分路清单 | gfwlist 的 URL（换源或本地文件都行）+ 条数 / 更新时间 |
| 随程序启动 | 勾选后每次开程序自动拉起两个实例；退出程序会一并停掉 |

**DNS over proxy 怎么落地**：dnscrypt-proxy 的 `http_proxy` 只作用于 DoH，把它指向本机核心后，核心按规则决定这些端点直连还是走上游。界面对远端解析器的 `sdns://` stamp 做了解码，把里面的域名和 IP 一起写进插件自己的 `proxy` 功能（`plugin:dns-split:doh`）——所以远端 DoH 走代理、国内 DoH 直连，各走各的。实测 `www.google.com`（名单内）解析耗时 0.22s，核心流量表里能看到 `dns.cloudflare.com → proxy → plugin:dns-split:doh → 200`。

**分路清单**：默认取 [gfwlist](https://github.com/gfwlist/gfwlist)（base64 编码的 Adblock Plus 语法）。解析时 `||example.com` 变成域名后缀，`@@` 例外连子域一起排除，正则与带 `*` 的花式规则直接跳过——它们无法变成 DNS 转发规则。命中的域名逐条写进 `forward-rules.txt`（`域名 127.0.0.1:5354`），主实例加载它就能分流。下载会先试本机代理、再试直连，还不成会提示把 `gfwlist.txt` 手动放进工作目录。

**生成的文件**都在 `<程序目录>/dns-split/`：`main.toml`、`remote.toml`、`forward-rules.txt`、`gfwlist.txt`、`main.log`、`remote.log`。界面上的「保存并应用」会重新生成、用 `dnscrypt-proxy -check` 校验、再按需重启；手改这些文件会在下次保存时被覆盖。

**第一次用**：

1. 在「插件 → 分路解析」里点「下载安装」（或确认已经找到的程序路径），选好国内 / 远端 DoH；
2. 点「更新名单」，等提示"分路清单已更新：N 条域名"；
3. 点「启动」，界面显示"运行中"；
4. 把系统 DNS 改成 `127.0.0.1`（主监听地址）——这一步需要管理员权限，程序不代劳。

**端口冲突**：如果之前用该目录的 `service-install.bat` 把 dnscrypt-proxy 装成了系统服务，它会一直占着 `127.0.0.1:53`。先以管理员身份运行同目录的 `service-uninstall.bat` 停掉旧服务，再回界面启动；否则会看到"已被占用"的提示。程序退出时 DNS 会跟着停，需要常驻的话可以把「随程序启动」勾上，或继续用系统服务方式。

## 关于 tunnel / MITM 模式

- `tunnel`（以及默认的 `auto`）：HTTPS 只建立隧道，能看到**域名、端口、流量、耗时**，看不到 URL 路径。下载流量永远不会被解密。
- `mitm`：本地签发证书、解密 HTTPS，能看到**完整 URL 路径**。需要安装本地 CA，只用于判定为 `proxy` 的网页域名；下载域名仍然直连、不解密。
  - Windows：`steam-boost-chain.exe -install-ca`
  - SteamOS：启动器 `-install-ca`（需要 `libnss3-tools` 提供 `certutil`）
  - CA 文件在 `certs/steam-boost-chain-ca.crt`，私钥在 `certs/steam-boost-chain-ca.key`，请勿外泄。
- `auto`：仅当存在带 `paths` 的规则时才启用 MITM，否则使用隧道。

## 常见问题

**Q：下载会变慢吗？**
正常情况下不会。下载域名在规则、默认走向、系统绕过列表三处都被判为直连；Steam 的 P2P 与 CM 连接不走 HTTP 代理。

**Q：关掉启动器后代理设置会残留吗？**
不会。启动器退出时读取 `proxy-backup-*.json` 恢复原设置。强制关机等异常情况下可手动删除该备份文件并恢复系统代理设置；加 `-keep-proxy` 可故意保留。

**Q：Steam 没走代理？**
确认面板里能看到请求；部分 Steam 版本在启动后才读取系统代理，需要完全退出 Steam 再用启动器打开。也可在启动器里用 `-steam <path>` 指定客户端路径。

**Q：如何只当监视器用？**
把 `upstream` 留空，所有请求都会按规则记录，但实际连接仍直连。

## 构建

```bash
# 一次性准备界面依赖（Windows 原生界面用 PySide6 + PyInstaller 打包）
python -m venv .venv
.venv/Scripts/pip install PySide6 pyinstaller

GO=/path/to/go/bin/go ./build.sh
```

`build.sh` 会依次：把开发版序号 `APP_ALPHA` +1（`SBC_ALPHA=<n>` 可指定）→ 生成图标与 syso → 编译 Windows 核心 → PyInstaller 打包界面（onedir，`steam-boost-chain.spec`）→ 编译 SteamOS 核心与 Go 启动器 → 自签名三个 exe → 组装 `dist/win64`、`dist/steamos` → 打包成 zip / tar.gz。

Windows 包结构是「一个 exe + 一个 `_internal` 目录 + 核心」：界面用 onedir 而不是 onefile，避免每次启动都把几十 MB 的 Qt 运行库解压到临时目录（那会让冷启动慢好几秒）。

## 源码仓库

源码托管在 GitLab：<https://gitlab.com/wknet1988/steam-boost-chain>

```bash
git clone https://gitlab.com/wknet1988/steam-boost-chain.git
```

本仓库默认忽略 `signing/*.pfx`（自签名证书含私钥，由 `sign.py` 在本机按需生成）、`dist/`、`.venv/`、`.gocache/` 与本地 `config.json`、`plugins/`，避免把私钥、构建产物和本机运行数据推上去。

## 许可与风险提示

本项目仅用于本地网络调试。MITM 模式会解密经过本机的 HTTPS 流量，请仅在自己的设备上使用，并妥善保管 CA 私钥。
