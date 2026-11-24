"""构建后自检：确认 zip 里该有的东西都在。

只检查"装配"层面的完整性（exe、运行时、配置、文档、插件），不校验签名。
发现缺件直接非零退出，避免把半成品当成发行包发出去。
"""
import os
import sys
import zipfile

NEED = [
    "steam-boost-chain.exe",
    "steam-boost-chain-core.exe",
    "config.json",
    "README.md",
    "icon.png",
    # 云存档+ 的引擎随包发布，缺了插件页就只能提示「引擎不可用」。
    "cloudsave/bin/ludonimbus-bridge.exe",
    "cloudsave/bin/ludonimbus-run.exe",
]


def main() -> int:
    archive = os.path.join("dist", "SteamBoostChain-win64.zip")
    if not os.path.isfile(archive):
        print(f"自检失败：找不到 {archive}")
        return 1
    with zipfile.ZipFile(archive) as z:
        names = {n.split("/", 1)[1] for n in z.namelist() if "/" in n}
        config = z.read("SteamBoostChain-win64/config.json").decode("utf-8")

    missing = [n for n in NEED if n not in names]
    if not any(n.startswith("plugins/") and n.endswith(".json") for n in names):
        missing.append("plugins/*.json")
    if "_internal/" not in {n.split("/", 1)[0] + "/" for n in names}:
        missing.append("_internal/")
    if missing:
        print("自检失败，包内缺少: " + ", ".join(missing))
        return 1
    if "\"gamesVersion\"" not in config:
        print("自检失败：config.json 缺少 gamesVersion")
        return 1
    print(f"  包内自检通过：{len(names)} 个条目")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
