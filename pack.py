"""Create distributable archives from dist/ folders.

Only an explicit whitelist is packaged, so stray backups, logs and editor temp
files left in the build directory never leak into a release archive. The
Windows build is a PyInstaller onedir bundle, so its `_internal` tree is packed
file by file.

Set SBC_WIN_DIR / SBC_LINUX_DIR to pack from a different staging directory --
useful when the app is running straight out of dist/win64 and its DLLs are
locked, so the tree there cannot be refreshed in place.
"""
import os
import tarfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")

WIN = os.environ.get("SBC_WIN_DIR") or os.path.join(DIST, "win64")
LINUX = os.environ.get("SBC_LINUX_DIR") or os.path.join(DIST, "steamos")

WIN_FILES = [
    "steam-boost-chain-core.exe",
    "steam-boost-chain.exe",
    "icon.png",
    "config.json",
    "README.md",
]
WIN_TREES = ["_internal", "plugins", "cloudsave"]
LINUX_FILES = [
    "steam-boost-chain-core",
    "steam-boost-chain",
    "icon.png",
    "config.json",
    "README.md",
    "install-steamos.sh",
]

with zipfile.ZipFile(os.path.join(DIST, "SteamBoostChain-win64.zip"), "w", zipfile.ZIP_DEFLATED) as z:
    for name in WIN_FILES:
        path = os.path.join(WIN, name)
        if os.path.isfile(path):
            z.write(path, os.path.join("SteamBoostChain-win64", name))
    for tree in WIN_TREES:
        base = os.path.join(WIN, tree)
        for folder, _dirs, files in os.walk(base):
            for name in files:
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, WIN)
                # cloudsave/data 是装好之后才有的运行时数据（配置、待上传、
                # 本地备份），不能跟着安装包发出去。
                if rel.startswith("cloudsave" + os.sep + "data"):
                    continue
                z.write(path, os.path.join("SteamBoostChain-win64", rel))

LINUX_TREES = ["plugins"]
EXECUTABLES = {"steam-boost-chain-core", "steam-boost-chain", "install-steamos.sh"}


def tar_filter(info):
    if os.path.basename(info.name) in EXECUTABLES:
        info.mode = 0o755
    else:
        info.mode = 0o644
    return info


with tarfile.open(os.path.join(DIST, "SteamBoostChain-steamos.tar.gz"), "w:gz") as t:
    for name in LINUX_FILES:
        path = os.path.join(LINUX, name)
        if os.path.isfile(path):
            t.add(path, os.path.join("SteamBoostChain-steamos", name), filter=tar_filter)
    for tree in LINUX_TREES:
        base = os.path.join(LINUX, tree)
        for folder, _dirs, files in os.walk(base):
            for name in files:
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, LINUX)
                t.add(path, os.path.join("SteamBoostChain-steamos", rel), filter=tar_filter)

print("archives written")
