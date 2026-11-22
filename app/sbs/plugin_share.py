"""游戏加速插件的分享码：一行混淆字符串，复制粘贴即可传给别人。

格式借鉴 SteamPatchLibrary 的分享码（不是加密，只是不让 URL / 域名明文出现在聊天框）::

    SBC1.<8 位校验和>.<自定义 83 进制密文>

编码管线：JSON → zlib → 以校验和为种子的异或 + 位置置换 → 自定义字符表。
校验和覆盖压缩后的载荷，改动任何一个字符都会校验失败；字符表不含空白和常见标点，
所以「另一份：」这类说明文字会被自动截掉。导入时同一 id 的域名取并集，
本机改过的名字 / 开关 / 备注 / Steam AppID 不会被覆盖。
"""

from __future__ import annotations

import hashlib
import json
import re
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALPHABET = (
    "Ktx[wZum&M1sd9SJQ!qDU*#Yn?EjA|57@-Nvf(^~2]ce3Xg{B8=F%LCyP}H06z)iRTr$pl+W_GhIbako4VO"
)
_BASE = len(ALPHABET)
_CHAR_INDEX = {ch: i for i, ch in enumerate(ALPHABET)}
PREFIX = "SBC1"
_DIGEST_SALT = b"SBC1:digest:v1:"
_STREAM_SALT = b"SBC1:stream:v1:"

MAX_TEXT_CHARS = 512 * 1024
MAX_TOKENS = 64
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_CIPHER_BYTES = 256 * 1024

_TOKEN_HEAD_RE = re.compile(r"^(SBC1)\.([0-9a-fA-F]{8})\.(.+)$", re.DOTALL)
_SPLIT_RE = re.compile(r"(?=SBC1\.)")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class ShareError(Exception):
    """分享字符串无法生成 / 无法识别 / 无法导入（用户可见的原因）。"""


@dataclass
class ImportResult:
    created: int = 0
    merged: int = 0
    hosts_added: int = 0
    plugins: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------ 编解码工具

def _expand(seed: bytes, size: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < size:
        out.extend(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:size])


def _order(ks: bytes, n: int) -> list[int]:
    return sorted(range(n), key=lambda i: ks[i * 4:i * 4 + 4])


def _scramble(blob: bytes, checksum: str) -> bytes:
    n = len(blob)
    ks = _expand(hashlib.sha256(_STREAM_SALT + checksum.encode("ascii")).digest(), n * 5)
    xored = bytes(b ^ ks[i] ^ ((i * 37 + 11) & 0xFF) for i, b in enumerate(blob))
    return bytes(xored[j] for j in _order(ks[n:], n))


def _unscramble(scrambled: bytes, checksum: str) -> bytes:
    n = len(scrambled)
    ks = _expand(hashlib.sha256(_STREAM_SALT + checksum.encode("ascii")).digest(), n * 5)
    xored = bytearray(n)
    for i, j in enumerate(_order(ks[n:], n)):
        xored[j] = scrambled[i]
    return bytes(xored[i] ^ ks[i] ^ ((i * 37 + 11) & 0xFF) for i in range(n))


def _to_digits(data: bytes) -> str:
    if len(data) > MAX_CIPHER_BYTES:
        raise ShareError("这份配置太大，不适合用分享字符串传递。")
    number = int.from_bytes(b"\x01" + data, "big")
    chars: list[str] = []
    while number:
        number, digit = divmod(number, _BASE)
        chars.append(ALPHABET[digit])
    return "".join(reversed(chars))


def _from_digits(body: str) -> bytes:
    number = 0
    for ch in body:
        digit = _CHAR_INDEX.get(ch)
        if digit is None:
            raise ShareError("分享字符串里混入了非法字符。")
        number = number * _BASE + digit
    if not number:
        raise ShareError("分享字符串内容为空。")
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    if raw[0] != 1:
        raise ShareError("分享字符串的编码已损坏。")
    return raw[1:]


# ------------------------------------------------------------ 对外接口

def _clean_plugin(plugin: Any) -> dict[str, Any]:
    if not isinstance(plugin, dict):
        raise ShareError("分享的配置根节点必须是 JSON 对象。")
    pid = str(plugin.get("id") or "").strip().lower()
    if not _ID_RE.match(pid):
        raise ShareError("分享的插件 id 不合法。")
    features: list[dict[str, Any]] = []
    for item in plugin.get("features") or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get("id") or "").strip().lower()
        if not fid:
            continue
        hosts = [str(h).strip().lower() for h in item.get("hosts") or [] if str(h).strip()]
        features.append({
            "id": fid,
            "name": str(item.get("name") or fid),
            "action": "direct" if item.get("action") == "direct" else "proxy",
            "enabled": bool(item.get("enabled", True)),
            "hosts": hosts,
        })
    if not features:
        raise ShareError("这份配置里没有可分享的加速方式。")
    result = dict(plugin)
    result["id"] = pid
    result["features"] = features
    return result


def encode_game(plugin: dict[str, Any]) -> str:
    payload = json.dumps(
        {"v": 1, "plugin": _clean_plugin(plugin)},
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    if len(payload) > MAX_JSON_BYTES:
        raise ShareError("这份配置太大，不适合用分享字符串传递。")
    blob = b"\x01" + zlib.compress(payload, 9)
    checksum = hashlib.sha256(_DIGEST_SALT + blob).hexdigest()[:8]
    return f"{PREFIX}.{checksum}.{_to_digits(_scramble(blob, checksum))}"


def _decode_token(body: str, checksum: str) -> dict[str, Any]:
    # 聊天软件常在后面跟说明文字；字符表不含中文和常见标点，先截断再逐字回退。
    cut = len(body)
    for i, ch in enumerate(body):
        if ch not in _CHAR_INDEX:
            cut = i
            break
    body = body[:cut]
    if len(body) < 16:
        raise ShareError("分享字符串不完整（缺少校验位或内容），请重新复制。")
    if len(body) > MAX_CIPHER_BYTES * 2:
        raise ShareError("分享字符串过长，已拒绝导入。")
    last_error = "校验失败"
    for trim in range(0, min(97, len(body) - 15)):
        candidate = body[:len(body) - trim]
        try:
            scrambled = _from_digits(candidate)
            if len(scrambled) > MAX_CIPHER_BYTES:
                raise ShareError("分享字符串过大。")
            blob = _unscramble(scrambled, checksum)
        except ShareError as exc:
            last_error = str(exc)
            continue
        if hashlib.sha256(_DIGEST_SALT + blob).hexdigest()[:8] != checksum.lower():
            continue
        if blob[:1] != b"\x01":
            raise ShareError("分享字符串的压缩标记损坏。")
        try:
            payload = zlib.decompress(blob[1:])
        except zlib.error as exc:
            raise ShareError(f"分享字符串的内容无法解压：{exc}") from exc
        if len(payload) > MAX_JSON_BYTES:
            raise ShareError("分享字符串解出的配置过大，已拒绝导入。")
        try:
            envelope = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ShareError(f"分享字符串的内容不是合法 JSON：{exc}") from exc
        if envelope.get("v") != 1:
            raise ShareError("分享字符串的版本不受支持，请用较新版本的程序生成。")
        return _clean_plugin(envelope.get("plugin"))
    raise ShareError(f"分享字符串校验不通过（{last_error}），请重新复制完整内容。")


def decode_share(text: str) -> list[dict[str, Any]]:
    """从一段文字里抽出所有分享码；空白忽略，重复 token 去重。"""
    compact = "".join(str(text or "").split())
    if len(compact) > MAX_TEXT_CHARS:
        raise ShareError("粘贴的内容过长，已拒绝导入。")
    chunks = [c for c in _SPLIT_RE.split(compact) if c.startswith(PREFIX + ".")]
    if not chunks:
        raise ShareError(f"没有识别到分享字符串。请复制以 {PREFIX}. 开头的完整内容。")
    if len(chunks) > MAX_TOKENS:
        raise ShareError(f"一次最多导入 {MAX_TOKENS} 份分享配置，请分批导入。")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for chunk in chunks:
        match = _TOKEN_HEAD_RE.match(chunk)
        if not match:
            raise ShareError("分享字符串不完整（缺少校验位或内容），请重新复制。")
        checksum, body = match.group(2), match.group(3)
        key = checksum.lower() + ":" + body
        if key in seen:
            continue
        seen.add(key)
        out.append(_decode_token(body, checksum))
    return out


def _merge_hosts(local: dict[str, Any], shared: dict[str, Any]) -> int:
    """同一 id 的功能域名取并集；本机名字/开关/Steam ID/备注保持原样。"""
    added = 0
    index = {str(f.get("id")): f for f in local.get("features") or []
             if isinstance(f, dict)}
    for item in shared.get("features") or []:
        fid = str(item.get("id") or "")
        current = index.get(fid)
        if current is None:
            new = dict(item)
            # 新增的代理功能默认不打开，免得导入后悄悄改变路由。
            if new.get("action") != "direct":
                new["enabled"] = False
            local.setdefault("features", []).append(new)
            index[fid] = new
            added += len(new.get("hosts") or [])
            continue
        seen = {str(h) for h in current.get("hosts") or []}
        for host in item.get("hosts") or []:
            if host in seen:
                continue
            current.setdefault("hosts", []).append(host)
            seen.add(host)
            added += 1
    return added


def import_shared(text: str, plugins_dir: Path) -> ImportResult:
    """解码并合并进插件目录；本机已有插件只补域名，不覆盖个性化设置。"""
    result = ImportResult()
    base = Path(plugins_dir)
    base.mkdir(parents=True, exist_ok=True)
    for shared in decode_share(text):
        path = base / f"{shared['id']}.json"
        if path.is_file():
            try:
                local = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(local, dict):
                    raise ValueError("根节点不是 JSON 对象")
            except (OSError, ValueError) as exc:
                raise ShareError(f"读取本机插件 {path.name} 失败：{exc}") from exc
            result.hosts_added += _merge_hosts(local, shared)
            result.merged += 1
            merged = local
        else:
            merged = shared
            result.created += 1
            result.hosts_added += sum(len(f.get("hosts") or [])
                                      for f in shared.get("features") or [])
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        result.plugins.append(merged)
    return result
