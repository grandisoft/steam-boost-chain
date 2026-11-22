"""游戏加速的 AI 接口：把「游戏名 + 加速方式」变成 plugins/<id>.json。

用户在这里配置任意 OpenAI 兼容的接口（OpenAI / DeepSeek / 通义千问 / Kimi /
硅基流动 / 本地 Ollama 都行），填入游戏名、勾选要覆盖的加速方式，模型就会
按统一格式输出一份插件配置；本模块负责把这份输出清洗成合法的插件文件：

    {"id": "...", "kind": "game", "name": "...", "features": [...]}

模型只负责"猜域名"，落盘的规则由这里把关：id 合法化、域名小写去重、
去掉带协议/路径的写法、直连域名从代理功能里剔除——核心按 features 匹配，
写错一个字段就等于这条规则不生效，所以宁可在写盘前严格一点。

接口设置存在程序目录下的 ai.json（与 config.json 同级，不是插件，不会被
插件目录扫描到）。API Key 是明文：这是单机便携版，没有系统凭据库可依赖。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import paths, utils

# 接口设置文件名。放在程序目录而不是插件目录：插件目录里的每个 *.json 都会被
# 当成插件加载，混进一份 API 配置只会让核心报"缺少 id/name"。
SETTINGS_NAME = "ai.json"

DEFAULTS: dict[str, Any] = {
    "baseUrl": "https://api.openai.com/v1",
    "apiKey": "",
    "model": "gpt-4o-mini",
    # auto：国内接口先直连、境外接口先走本机核心；direct：只直连；proxy：只经核心。
    # 国内接口（DeepSeek、通义）直连最快；OpenAI 这类被墙的走代理，免得等满超时。
    "netMode": "auto",
    "timeout": 90,
}

NET_MODES: tuple[tuple[str, str], ...] = (
    ("auto", "自动（国内接口直连，境外接口优先代理）"),
    ("direct", "只走直连"),
    ("proxy", "只走本机代理"),
)

# 自动模式下按接口域名决定先直连还是先走代理：国内的这些接口直连最快，
# 而 OpenAI 这类如果不先走代理，往往要等满超时才回落，白白多等一分多钟。
DOMESTIC_HOSTS: tuple[str, ...] = (
    "api.deepseek.com",
    "dashscope.aliyuncs.com",
    "api.moonshot.cn",
    "api.siliconflow.cn",
    "open.bigmodel.cn",
    "api.minimax.chat",
    "qianfan.baidubce.com",
)

# 常见服务商预设：只影响"点一下填空"，填完仍然可以手改。
PRESETS: tuple[tuple[str, str, str], ...] = (
    ("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
    ("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("通义千问（DashScope 兼容）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ("Kimi（Moonshot）", "https://api.moonshot.cn/v1", "moonshot-v1-8k"),
    ("硅基流动", "https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-72B-Instruct"),
    ("Ollama（本地）", "http://127.0.0.1:11434/v1", "qwen2.5:7b"),
    ("自定义", "", ""),
)


@dataclass(frozen=True)
class Method:
    """一种加速方式：对应插件里的一条 feature，action 决定走代理还是直连。"""

    id: str
    name: str
    action: str
    hint: str
    checked: bool = True


# 顺序就是界面上的顺序。下载有两种：默认直连（补丁动辄几十 GB，走代理只会把
# 上游带宽吃满，而且 CDN 本来就在国内），拉不动时才换成走代理；这两项互斥，
# 见 MUTEX_GROUPS。其余几项都是"连不上才需要加速"的请求。
# 「登录授权」单列一项：登录页上的第三方授权跳的是 Google / Apple 这些外部域名，
# 不登记就会按默认直连，表现是点完授权一直转圈。
METHODS: tuple[Method, ...] = (
    Method("prelogin", "登录前请求", "proxy",
           "启动器、公告、账号登录、SDK 与网关等登录前会碰到的接口"),
    Method("auth", "登录授权", "proxy",
           "登录页跳出去做授权的第三方域名：Google / Apple / Facebook / X，"
           "以及 reCAPTCHA 一类人机校验"),
    Method("version", "版本检测", "proxy",
           "检查更新、分支 / 清单 / 包信息接口"),
    Method("ingame", "游戏内联机", "proxy",
           "对局服务器、匹配与大厅长连接（只在确实连不上时勾）", checked=False),
    Method("download-proxy", "下载更新（代理）", "proxy",
           "补丁与资源 CDN 也走上游代理：只在直连完全拉不动时才勾，"
           "几十 GB 会吃满带宽", checked=False),
    Method("download", "下载更新（直连）", "direct",
           "补丁与资源 CDN，直连避免占满代理带宽"),
)

METHOD_BY_ID: dict[str, Method] = {m.id: m for m in METHODS}

# AI 生成的插件会在插件文件里留一个标记：settings.ai。核心不认识 settings 的内容，
# 但会原样保留（界面保存、升级合并都不会丢），所以界面能靠它认出"这是 AI 加的插件"。
AI_NOTE_TAG = "AI 生成（"


def is_ai_plugin(plugin: Any) -> bool:
    """插件是不是 AI 生成的：settings.ai 标记优先，早期生成的再看 note 里的标签。"""
    if not isinstance(plugin, dict):
        return False
    settings = plugin.get("settings")
    if isinstance(settings, dict) and isinstance(settings.get("ai"), dict):
        return True
    return AI_NOTE_TAG in str(plugin.get("note") or "")

# 互斥组：同一组里只能勾一个（下载要么走代理、要么直连），界面点一个会取消
# 另一个，这里再做一次兜底，避免调用方同时传进来两项。
MUTEX_GROUPS: tuple[tuple[str, ...], ...] = (("download-proxy", "download"),)


def resolve_methods(method_ids: Sequence[str]) -> list[Method]:
    """把勾选的 id 变成 Method 列表：按界面顺序排，互斥组只留先出现的一个。"""
    wanted = {str(mid).strip() for mid in method_ids or ()}
    picked: list[Method] = []
    taken: set[str] = set()
    for method in METHODS:
        if method.id not in wanted or method.id in taken:
            continue
        group = next((g for g in MUTEX_GROUPS if method.id in g), ())
        if any(peer in taken for peer in group):
            continue
        picked.append(method)
        taken.add(method.id)
    return picked

def default_methods() -> list[Method]:
    """Easy 模式用的默认加速方式：界面上默认勾选的预置组合。"""
    return resolve_methods([m.id for m in METHODS if m.checked])


def build_template(game: str, methods: Sequence[Method], vendor: str = "") -> dict[str, Any]:
    """Easy 模式：只凭游戏名生成一份"待补全域名"的插件骨架。

    不请求任何接口——hosts 故意留空，提示词会让在线 AI 填。id 的规则和
    normalize_plugin 保持一致，这样粘贴回来导入时不会突然换一个文件名。
    """
    name = (game or "").strip()
    pid = slugify(name, fallback=name) or slugify(name, fallback="ai-game")
    if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", pid):
        pid = "ai-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    note = f"{vendor} 的" if vendor else ""
    return {
        "id": pid,
        "kind": "game",
        "name": name,
        "note": f"{note}{name}的启动器、账号、版本检测与下载域名（Easy 模板，待补全）",
        "enabled": True,
        "features": [
            {"id": m.id, "name": m.name, "action": m.action,
             "enabled": m.action != "direct", "hosts": []}
            for m in methods
        ],
    }


# 域名：允许在任意标签里出现 *（内置插件就有 aki-config-*.aki-game.net 这种
# 中间通配），但必须是合法主机名，不能带协议、端口、路径。
_HOST_RE = re.compile(
    r"^(?=.{3,253}$)(?:[a-z0-9*](?:[a-z0-9*-]{0,61}[a-z0-9*])?\.)+[a-z]{2,24}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class AIError(RuntimeError):
    """接口调用或配置生成失败，消息直接给界面看。"""


class PluginExists(AIError):
    """同名插件文件已存在（界面据此询问是否覆盖）。"""


# ----------------------------------------------------------------------
# 设置读写
# ----------------------------------------------------------------------
def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in (patch or {}).items():
        out[key] = value
    return out


def settings_path(root: Path | None = None) -> Path:
    return (root or paths.app_root()) / SETTINGS_NAME


def load_settings(root: Path | None = None) -> dict[str, Any]:
    """读 ai.json；文件不存在或写坏了都回落到默认值，界面不会因此打不开。"""
    path = settings_path(root)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    merged = _merge(DEFAULTS, stored)
    merged["timeout"] = _clamp_int(merged.get("timeout"), 10, 600, DEFAULTS["timeout"])
    if str(merged.get("netMode")) not in {mode for mode, _ in NET_MODES}:
        merged["netMode"] = DEFAULTS["netMode"]
    return merged


def save_settings(root: Path | None, settings: dict[str, Any]) -> dict[str, Any]:
    """原子写回 ai.json；Key 明文保存，但至少把文件权限收到 600（POSIX）。"""
    merged = _merge(DEFAULTS, settings or {})
    merged["baseUrl"] = normalize_base_url(str(merged.get("baseUrl") or ""))
    merged["apiKey"] = str(merged.get("apiKey") or "").strip()
    merged["model"] = str(merged.get("model") or "").strip()
    merged["timeout"] = _clamp_int(merged.get("timeout"), 10, 600, DEFAULTS["timeout"])
    if str(merged.get("netMode")) not in {mode for mode, _ in NET_MODES}:
        merged["netMode"] = DEFAULTS["netMode"]
    path = settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return merged


def _clamp_int(value: Any, low: int, high: int, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


# ----------------------------------------------------------------------
# 接口细节
# ----------------------------------------------------------------------
def normalize_base_url(url: str) -> str:
    """允许用户填到 /chat/completions，也允许只填到 /v1。"""
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def chat_endpoint(url: str) -> str:
    return normalize_base_url(url) + "/chat/completions"


def models_endpoint(url: str) -> str:
    return normalize_base_url(url) + "/models"


def slugify(text: str, fallback: str = "") -> str:
    """插件 id：小写字母/数字/短横线；纯中文名退化成一个稳定的短哈希。

    "原神国际服" 这类名字压不出英文 slug，用名字的 sha1 前 6 位当后缀：
    同一个名字每次生成同一个 id，重跑不会变成新插件。
    """
    slug = _SLUG_RE.sub("-", (text or "").strip().lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:48].strip("-")
    if slug and re.search(r"[a-z]", slug):
        return slug
    seed = fallback or text
    if seed:
        return "ai-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:6]
    return "ai-plugin"


_STEAM_APPID_LIMIT = 10_000_000


def steam_app_id(value: Any) -> int:
    """把 AppID 变成可用的正整数；0 表示"没有 Steam 版"。

    模型偶尔会回商店链接、游戏名或 0，这些一律当成没给——界面上显示一个点不开
    的 AppID 比不显示更糟。调用方也可以是手填的插件字段，所以这里同样宽容：
    "3513350"、"https://store.steampowered.com/app/3513350/" 都认。
    """
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, int):
        number = value
    else:
        match = re.search(r"\d{2,9}", str(value))
        if not match:
            return 0
        number = int(match.group(0))
    return number if 0 < number < _STEAM_APPID_LIMIT else 0


def _clean_hosts(items: Iterable[Any]) -> tuple[list[str], list[str]]:
    """清洗域名：小写、去协议/路径/端口、校验格式、去重。返回 (可用, 被丢弃)。"""
    hosts: list[str] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        raw = str(item or "").strip()
        if not raw:
            continue
        host = raw.lower()
        host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host)
        host = host.split("/")[0].split("?")[0].split("#")[0]
        host = host.split("@")[-1]
        # 只去掉真正的端口（IPv6 不在支持范围内，插件匹配本来也只认主机名）
        if host.count(":") == 1:
            host = host.split(":")[0]
        host = host.strip().strip(".").strip()
        if not host or host in seen:
            continue
        if not _HOST_RE.match(host):
            dropped.append(raw)
            continue
        seen.add(host)
        hosts.append(host)
    return hosts, dropped


# ----------------------------------------------------------------------
# 提示词
# ----------------------------------------------------------------------
def _method_lines(methods: Sequence[Method]) -> str:
    return "\n".join(
        f"- {m.id}（{m.name}，action={m.action}）：{m.hint}" for m in methods)


def build_messages(game: str, methods: Sequence[Method], vendor: str = "") -> list[dict[str, str]]:
    """告诉模型：只输出严格 JSON，域名宁少勿造，功能只用勾选的那几项。"""
    example = {
        "id": slugify(game) if slugify(game) != "ai-plugin" else "ai-game",
        "name": game,
        "note": "一句话说明这组域名的用途",
        "features": [{"id": m.id, "hosts": ["*.example.com"]} for m in methods[:2]],
    }
    system = (
        "你是游戏加速器的插件配置助手。你把一款游戏（通常是国际服/外服）的"
        "网络请求域名整理成 JSON 插件配置。只输出 JSON，不要解释，不要 Markdown 代码块。"
    )
    user = f"""游戏：{game}
平台/厂商：{vendor or "未提供"}

需要覆盖的加速方式（只输出这几项，id 必须原样使用）：
{_method_lines(methods)}

输出格式（严格 JSON，features 只放上面列出的 id）：
{json.dumps(example, ensure_ascii=False, indent=2)}

规则：
1. 域名必须是该游戏官方、启动器、账号系统或 CDN 实际使用的域名；不确定就不要写，不要编造。
2. 可用通配符，如 *.example.com 覆盖全部子域，aki-config-*.example.net 这种中间通配也可以。
3. 只写主机名：小写，不带 https://、路径、端口。
4. 下载相关域名只放进 download（直连）或 download-proxy（代理）里的那一个——两者互斥，
   只输出被勾选的那一项；无论如何不要把下载 / 补丁 CDN 域名塞进其它走代理的项。
5. 某一类确实找不到可靠域名，就不要输出该 feature；每类 1~12 个域名即可。
6. id 只用小写字母、数字和短横线，尽量用游戏英文名（如 genshin-impact-global）。
7. note 用一句中文说明这组域名覆盖什么，不要超过 60 字。
8. 如果这款游戏确实在 Steam 上架、并且你确定它的 AppID，额外输出 "steamAppId": 数字
   （如鸣潮国际服是 3513350）。不确定就不要写这个字段——填错比不写更糟；
   只在自家启动器 / Epic 上架的游戏（如崩坏星穹铁道）不要写。"""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_easy_prompt(game: str, methods: Sequence[Method], vendor: str = "",
                      template: dict[str, Any] | None = None) -> str:
    """Easy 模式给在线 AI 用的完整提示语（把 Pro 模式的规则 + 模板拼在一起）。

    在线聊天窗口没有 system/user 之分，所以两条消息合成一段纯文本，用户复制粘贴即可。
    """
    template = template or build_template(game, methods, vendor)
    system, user = build_messages(game, methods, vendor)
    return (
        f"{system['content']}\n\n{user['content']}\n\n"
        "下面是一份按默认加速方式生成的模板。请保留 id、kind、name、enabled，"
        "以及每个 feature 的 id / name / action / enabled 原样，"
        "只把 hosts 数组补成这款游戏真实使用的域名；没把握的类别就留空数组，"
        "不要新增模板里没有的 feature。"
        "最后只输出补全后的完整 JSON，不要解释、不要 Markdown。\n\n"
        f"{json.dumps(template, ensure_ascii=False, indent=2)}"
    )


# ----------------------------------------------------------------------
# 解析与清洗
# ----------------------------------------------------------------------
def parse_json_reply(text: str) -> dict[str, Any]:
    """从模型回复里取出 JSON：容忍 ```json 围栏、前后解释文字。"""
    body = (text or "").strip()
    if not body:
        raise AIError("接口返回了空内容")
    body = _FENCE_RE.sub("", body).strip()
    try:
        data = json.loads(body)
    except ValueError:
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            raise AIError("模型返回的内容不是 JSON：" + body[:120].replace("\n", " "))
        try:
            data = json.loads(body[start:end + 1])
        except ValueError as exc:
            raise AIError(f"模型返回的 JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise AIError("模型返回的 JSON 不是对象")
    return data


def normalize_plugin(raw: dict[str, Any], game: str, methods: Sequence[Method],
                     model: str = "") -> tuple[dict[str, Any], list[str]]:
    """把模型输出变成插件文件：功能只留勾选的、域名清洗、直连优先。

    返回 (plugin, notes)。notes 是给用户看的调整说明（丢了哪些域名/功能）。
    """
    if not isinstance(raw, dict):
        raise AIError("模型返回的配置格式不对")
    notes: list[str] = []
    wanted = {m.id: m for m in methods}
    by_name = {m.name: m for m in methods}
    collected: dict[str, list[str]] = {}

    for item in raw.get("features") or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get("id") or "").strip().lower()
        if fid not in wanted:
            matched = by_name.get(str(item.get("name") or "").strip())
            fid = matched.id if matched else ""
        if not fid:
            label = str(item.get("id") or item.get("name") or "?").strip()
            notes.append(f"忽略了未勾选的加速方式：{label}")
            continue
        hosts, dropped = _clean_hosts(item.get("hosts") or [])
        if dropped:
            notes.append(f"{wanted[fid].name}：丢弃了 {len(dropped)} 个无效域名"
                         f"（{', '.join(dropped[:3])}）")
        collected.setdefault(fid, []).extend(hosts)

    # 直连优先：同一个域名既在代理清单又在下载清单里时，核心也按直连处理，
    # 留在代理清单里只会让用户以为"下载也在过代理"。
    direct_ids = {m.id for m in methods if m.action == "direct"}
    direct_hosts: set[str] = set()
    for fid in direct_ids:
        direct_hosts.update(collected.get(fid, []))
    if direct_hosts:
        for fid in list(collected):
            if fid in direct_ids:
                continue
            kept = [h for h in collected[fid] if h not in direct_hosts]
            if len(kept) != len(collected[fid]):
                notes.append(f"{wanted[fid].name}：{len(collected[fid]) - len(kept)} 个域名"
                             f"与下载清单重复，已按直连处理")
            collected[fid] = kept

    features: list[dict[str, Any]] = []
    for method in METHODS:
        if method.id not in wanted:
            continue
        hosts = collected.get(method.id) or []
        # 代理功能去重后再合并一次（模型可能把同一域名拆进两个 feature）
        unique: list[str] = []
        seen: set[str] = set()
        for host in hosts:
            if host not in seen:
                seen.add(host)
                unique.append(host)
        if not unique:
            notes.append(f"{method.name}：模型没有给出可用域名，这一项跳过")
            continue
        features.append({
            "id": method.id,
            "name": method.name,
            "action": method.action,
            "enabled": method.action != "direct",
            "hosts": unique,
        })

    if not features:
        raise AIError("模型没有返回任何可用域名，换个模型或把游戏名写得更具体（含厂商/服务器）再试")

    name = str(raw.get("name") or "").strip() or game.strip()
    pid = slugify(str(raw.get("id") or ""), fallback=name) or slugify(name, fallback=name)
    if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", pid):
        pid = "ai-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]

    note = str(raw.get("note") or "").strip()
    if len(note) > 160:
        note = note[:159] + "…"
    tag = f"{AI_NOTE_TAG}{model or '未知模型'}）：{'、'.join(m.name for m in methods)}"
    note = f"{note} {tag}".strip()

    appid = steam_app_id(raw.get("steamAppId") or raw.get("steam_app_id")
                        or raw.get("steamAppID") or raw.get("appid"))

    plugin = {
        "id": pid,
        "kind": "game",
        "name": name,
        "note": note,
        "enabled": True,
        # settings 核心不解析、只原样保存：界面据此显示"删除"按钮。
        "settings": {"ai": {"model": model or "", "methods": [m.id for m in methods]}},
        "features": features,
    }
    if appid:
        # 只有模型确信游戏在 Steam 上架时才写；没有这个字段就是"没有 Steam 版"。
        plugin["steamAppId"] = appid
        notes.append(f"Steam AppID {appid}：由模型提供，建议点开商店页核对一下")
    return plugin, notes


def describe(plugin: dict[str, Any]) -> list[str]:
    """给界面用的摘要：每种加速方式多少条域名、总共多少条。"""
    lines = []
    total = 0
    for feature in plugin.get("features") or []:
        hosts = feature.get("hosts") or []
        total += len(hosts)
        tag = "直连" if str(feature.get("action")) == "direct" else "代理"
        lines.append(f"{feature.get('name')}（{tag}）　{len(hosts)} 个域名")
    lines.append(f"共 {len(plugin.get('features') or [])} 项、{total} 个域名")
    appid = steam_app_id(plugin.get("steamAppId"))
    if appid:
        lines.append(f"Steam AppID {appid}")
    return lines


# ----------------------------------------------------------------------
# 调用接口
# ----------------------------------------------------------------------
class AIPlanner:
    """一个 AI 接口客户端 + 插件生成器。所有网络调用都是阻塞的，由界面丢线程跑。"""

    def __init__(self, ctx: Any | None = None, root: Path | None = None) -> None:
        self.ctx = ctx
        self.root = root
        self._settings: dict[str, Any] | None = None

    # ---------------- 设置 ----------------
    def reload(self) -> None:
        self._settings = None

    @property
    def settings(self) -> dict[str, Any]:
        if self._settings is None:
            self._settings = load_settings(self.root)
        return self._settings

    def save(self, settings: dict[str, Any]) -> dict[str, Any]:
        self._settings = save_settings(self.root, settings)
        return self._settings

    # ---------------- HTTP ----------------
    def _proxy_url(self) -> str:
        listen = ""
        if self.ctx is not None:
            try:
                listen = str(self.ctx.listen or "")
            except Exception:  # noqa: BLE001
                listen = ""
        return f"http://{listen}" if listen else ""

    def _attempts(self, url: str) -> list[bool]:
        """按 netMode 给出"是否经代理"的尝试顺序。

        auto 会看接口域名：DeepSeek / 通义这些国内接口先直连，OpenAI 这类
        先走代理——否则后者要等满超时才回落，用户会以为界面卡死了。
        """
        mode = str(self.settings.get("netMode") or "auto")
        proxy = self._proxy_url()
        if mode == "direct" or not proxy:
            return [False]
        if mode == "proxy":
            return [True]
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        domestic = (not host or host == "localhost" or host.startswith("127.")
                    or host in ("::1", "[::1]") or host.endswith(DOMESTIC_HOSTS))
        return [False, True] if domestic else [True, False]

    def _open(self, url: str, payload: dict[str, Any] | None,
              method: str = "POST") -> dict[str, Any]:
        timeout = _clamp_int(self.settings.get("timeout"), 10, 600, 90)
        api_key = str(self.settings.get("apiKey") or "").strip()
        body = None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "steam-boost-chain-ai",
        }
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        last_error: Exception | None = None
        for use_proxy in self._attempts(url):
            handlers: list[Any] = []
            if use_proxy:
                proxy = self._proxy_url()
                handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            else:
                # 明确空代理：环境变量里的 HTTP(S)_PROXY 不该影响"直连"语义
                handlers.append(urllib.request.ProxyHandler({}))
            opener = urllib.request.build_opener(*handlers)
            request = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                with opener.open(request, timeout=timeout) as resp:
                    raw = resp.read()
                try:
                    data = json.loads(raw.decode("utf-8", "replace") or "{}")
                except ValueError as exc:
                    raise AIError(f"接口返回的不是 JSON：{raw[:120].decode('utf-8', 'replace')}") from exc
                if not isinstance(data, dict):
                    raise AIError("接口返回的 JSON 不是对象")
                return data
            except urllib.error.HTTPError as exc:
                raise _http_error(exc) from exc
            except AIError:
                raise
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                last_error = exc
                utils.log().warning(
                    "AI 接口请求失败（%s，%s）: %s", url,
                    "经代理" if use_proxy else "直连", exc)
        hint = "；被墙的接口可以在「网络」里选「只走本机代理」" if self._proxy_url() else ""
        raise AIError(f"连接 AI 接口失败：{last_error}{hint}")

    def probe(self) -> list[str]:
        """GET /models：验证地址与 Key，顺便看看有哪些模型可用。"""
        if not normalize_base_url(str(self.settings.get("baseUrl") or "")):
            raise AIError("先填接口地址（例如 https://api.openai.com/v1）")
        data = self._open(models_endpoint(str(self.settings.get("baseUrl"))), None, "GET")
        items = data.get("data") if isinstance(data.get("data"), list) else data.get("models")
        names: list[str] = []
        for item in items or []:
            if isinstance(item, dict):
                name = str(item.get("id") or item.get("name") or "").strip()
            else:
                name = str(item or "").strip()
            if name:
                names.append(name)
        return names

    def generate(self, game: str, method_ids: Sequence[str], vendor: str = "") -> dict[str, Any]:
        """问模型要一份插件配置，清洗后返回（不落盘）。"""
        game = (game or "").strip()
        if not game:
            raise AIError("先填游戏名")
        methods = resolve_methods(method_ids)
        if not methods:
            raise AIError("至少勾选一种加速方式")
        base = normalize_base_url(str(self.settings.get("baseUrl") or ""))
        model = str(self.settings.get("model") or "").strip()
        if not base:
            raise AIError("先填接口地址（例如 https://api.openai.com/v1）")
        if not model:
            raise AIError("先填模型名（例如 gpt-4o-mini）")

        payload = {
            "model": model,
            "messages": build_messages(game, methods, vendor),
            "temperature": 0.2,
            "max_tokens": 2000,
            "stream": False,
        }
        data = self._open(chat_endpoint(base), payload)
        content = _message_text(data)
        raw = parse_json_reply(content)
        plugin, notes = normalize_plugin(raw, game, methods, model)
        return {
            "plugin": plugin,
            "notes": notes,
            "model": model,
            "path": str(self.plugin_path(plugin)),
            "summary": describe(plugin),
        }

    # ---------------- 落盘 ----------------
    @property
    def plugins_dir(self) -> Path:
        if self.ctx is not None:
            try:
                return Path(self.ctx.plugins_dir)
            except Exception:  # noqa: BLE001
                pass
        return (self.root or paths.app_root()) / "plugins"

    def plugin_path(self, plugin: dict[str, Any]) -> Path:
        pid = str(plugin.get("id") or "").strip()
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", pid):
            raise AIError(f"插件 id 不合法：{pid!r}")
        return self.plugins_dir / f"{pid}.json"

    def write(self, plugin: dict[str, Any], overwrite: bool = False) -> Path:
        """写 plugins/<id>.json：格式与内置插件一致，核心重新扫描即可加载。"""
        path = self.plugin_path(plugin)
        if path.exists() and not overwrite:
            raise PluginExists(
                f"插件 {path.name} 已存在。换一个游戏名，或确认覆盖后重试。")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(plugin, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            raise AIError(f"写入插件文件失败：{exc}") from exc
        return path


def _http_error(exc: urllib.error.HTTPError) -> AIError:
    """把 HTTP 错误翻译成人能看懂的一句话，尽量带上服务端 message。"""
    code = int(getattr(exc, "code", 0) or 0)
    detail = ""
    try:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(body)
            detail = _error_detail(payload)
        except ValueError:
            detail = body.strip()[:200]
    except Exception:  # noqa: BLE001 - 读不到错误体就算了
        detail = ""
    hints = {
        400: "接口拒绝了这次请求（模型名可能不对）",
        401: "API Key 无效或未授权",
        403: "这个 Key 没有该模型的权限，或地区被限制",
        404: "接口地址不对（常见原因：少了 /v1）",
        429: "请求太频繁或额度用完了",
        500: "服务端出错",
        502: "网关错误",
        503: "服务暂时不可用",
    }
    hint = hints.get(code, f"接口返回 HTTP {code}")
    if code in hints:
        hint = f"{hint}（HTTP {code}）"
    return AIError(hint + (f"：{detail}" if detail else ""))


def _error_detail(payload: Any) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            for key in ("message", "msg", "detail"):
                if error.get(key):
                    return str(error[key])[:200]
        if isinstance(error, str):
            return error[:200]
        for key in ("message", "msg", "detail"):
            if payload.get(key):
                return str(payload[key])[:200]
    return ""


def _message_text(data: dict[str, Any]) -> str:
    """取出 choices[0].message.content；兼容 content 为分段数组的服务商。"""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        # 有些兼容层把错误放在 200 里
        detail = _error_detail(data)
        raise AIError(detail or "接口没有返回 choices，检查接口地址是否为 OpenAI 兼容格式")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise AIError("接口返回的 choices 里没有 message")
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "output_text"):
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        content = "".join(parts)
    text = str(content or "").strip()
    if not text:
        raise AIError("模型返回了空内容" + (
            "（模型可能不支持该格式，换一个指令跟随更好的模型）"))
    return text
