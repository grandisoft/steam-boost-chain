"""插件分类（kind）的用户可见文案。

侧栏「插件」分组里，一个 kind 就是一个入口；同一 kind 的插件共用一套引擎，
差别只在各自的配置。新增一类插件只要在这里登记一行，再把 JSON 放进插件目录，
侧栏和页面就会自动多出一个入口。
"""

from __future__ import annotations

from typing import Any

GAME = "game"
DNS = "dns"
SWITCHER = "switcher"
HOTSPOT = "hotspot"
CLOUDSYNC = "cloudsave"
DEFAULT_ICON = "◆"

KINDS: dict[str, dict[str, str]] = {
    GAME: {
        "title": "游戏加速",
        "icon": "⚡",
        "note": (
            "一款游戏一个插件，所有游戏加速插件共用同一套引擎（登录前请求走代理、"
            "下载更新直连），插件文件里只填域名和开关。把 JSON 放进插件目录再点"
            "「重新扫描」即可加新游戏；也可以用页面顶部的 AI 接口按游戏名自动生成。"),
    },
    SWITCHER: {
        "title": "快速切换",
        "icon": "⇄",
        "note": (
            "读取 Steam 本地记住的账号，带头像与昵称列出；切换时改 loginusers.vdf "
            "与自动登录注册表项，再按所选参数（-dev / -websocket / -multi）重启 Steam。"),
    },
    HOTSPOT: {
        "title": "链式热点",
        "icon": "◉",
        "note": (
            "接管 Windows「移动热点」的流量，把连上来的手机、掌机接到本程序。分路模式下"
            "先按规则判断再决定走上游还是直连；全局模式下所有流量一律进上游。"
            "热点本身由系统托管，流量接管依赖 WinDivert（首次使用下载），需要管理员权限。"),
    },
    DNS: {
        "title": "分路解析",
        "icon": "◈",
        "note": (
            "按域名把查询分给两套解析器：国内域名走国内 DoH，分路清单里的域名走"
            "远端 DoH（可经上游代理）。两个 dnscrypt-proxy 实例都由这里生成配置并托管。"),
    },
    CLOUDSYNC: {
        "title": "云存档+",
        "icon": "☁",
        "note": (
            "内置 Ludonimbus 同步引擎（源码随本程序发布，不用另装）：非 Steam 游戏、"
            "模拟器、民间移植版的存档，启动前从你自己的云盘拉取、退出后上传，每个版本"
            "都留档，随时能回滚。"),
    },
}


def kind_of(plugin: dict[str, Any]) -> str:
    """插件所属分类；老插件文件没有 kind 字段，按游戏加速处理。"""
    return str(plugin.get("kind") or GAME)


# 已下线插件：老版本 configs/plugins 目录里还会留着它，但不能再进入侧栏、
# 插件列表或任何可点入口。相关实现代码留在仓库里，恢复时删掉这两行即可。
HIDDEN_PLUGIN_IDS = frozenset({"chain-hotspot"})
HIDDEN_KINDS = frozenset({HOTSPOT})


def is_hidden(plugin: dict[str, Any]) -> bool:
    """插件是否已下线（按 id 或 kind 判断）。"""
    return (str(plugin.get("id") or "") in HIDDEN_PLUGIN_IDS
            or kind_of(plugin) in HIDDEN_KINDS)


def visible(plugins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤掉已下线的插件，供侧栏分类与插件列表共用。"""
    return [p for p in plugins or [] if not is_hidden(p)]


def title(kind: str) -> str:
    return str((KINDS.get(kind) or {}).get("title") or kind)


def icon(kind: str) -> str:
    return str((KINDS.get(kind) or {}).get("icon") or DEFAULT_ICON)


def note(kind: str) -> str:
    return str((KINDS.get(kind) or {}).get("note")
               or "插件来自插件目录里的 JSON 文件，把文件放进去再点「重新扫描」即可生效。")
