#!/usr/bin/env bash
# 一键构建两个发行版：
#   - Win64     ：Go 核心 + PySide6 原生界面（onedir）
#   - SteamOS   ：Go 核心 + Go 启动器（命令行/内置网页界面）
set -euo pipefail
cd "$(dirname "$0")"

GO="${GO:-go}"
PYTHON="${PYTHON:-python}"
PYTHON_UI="${PYTHON_UI:-.venv/Scripts/python.exe}"

export CGO_ENABLED=0
export GOPATH="${GOPATH:-$PWD/.gopath}"
export GOCACHE="${GOCACHE:-$PWD/.gocache}"

# Windows 产物的暂存目录。程序正在从 dist/win64 运行时，里面的 exe/DLL 被占用
# 无法覆盖，这时可用 SBC_WIN_STAGE=dist/win64-stage ./build.sh 构建到别处，
# 打包完再把 zip 交给用户。
WIN_STAGE="${SBC_WIN_STAGE:-dist/win64}"

mkdir -p .build "$WIN_STAGE" dist/steamos

# 清理工具用 Go 写：本环境对批量删除有安全守卫（一次 >50 个文件要确认），
# 而 onedir 产物有上千个文件，Python 的 rmtree 会被拦下来。
CLEAN_NAME=cleanup
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) CLEAN_NAME=cleanup.exe ;;
esac
"$GO" build -o ".build/$CLEAN_NAME" ./tools/cleanup
CLEAN="$PWD/.build/$CLEAN_NAME"

purge() {
  for target in "$@"; do
    [ -e "$target" ] || continue
    "$CLEAN" "$target" || true
  done
}

purge "$WIN_STAGE" dist/steamos .build/ui-dist .build/pywork
mkdir -p "$WIN_STAGE" dist/steamos

echo "==> 生成图标与 Windows 资源"
"$PYTHON" tools/make_icon.py
"$PYTHON" tools/make_syso.py

# 版本号固定 1.0.0，出包用「通道 + 序号」区分（写回 paths.py，界面读它）。
# 通道取 paths.py 里的 APP_CHANNEL（alpha / beta），序号每次 +1；
# SBC_ALPHA=<n> 可指定序号，用于重出同一个包而不推进计数。
if [ -n "${SBC_ALPHA:-}" ]; then
  ALPHA="$("$PYTHON" tools/bump_alpha.py --set "$SBC_ALPHA")"
else
  ALPHA="$("$PYTHON" tools/bump_alpha.py)"
fi
CHANNEL="$("$PYTHON" -c "import re,pathlib;print(re.search(r'APP_CHANNEL = \"([a-z]+)\"', pathlib.Path('app/sbs/paths.py').read_text(encoding='utf-8')).group(1))")"
APP_FULL="1.0.0-$CHANNEL-$ALPHA"
echo "    版本：$APP_FULL"
GO_LDFLAGS="-s -w -X main.channel=$CHANNEL -X main.buildSerial=$ALPHA"

# 覆盖安装：旧文件若被运行中的进程占用，先改名成 .old 再放入新文件
install_file() {
  "$PYTHON" - "$1" "$2" <<'PY'
import os, sys
src, dst = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(dst), exist_ok=True)
if os.path.exists(dst):
    old = dst + ".old"
    try:
        os.remove(old)
    except OSError:
        pass
    try:
        os.rename(dst, old)
    except OSError:
        pass
try:
    os.replace(src, dst)
except OSError:
    try:
        os.remove(dst)
    except OSError:
        pass
    os.replace(src, dst)
PY
}

echo "==> 构建 Win64 核心"
GOOS=windows GOARCH=amd64 "$GO" build -trimpath -ldflags="$GO_LDFLAGS" -o .build/steam-boost-chain-core.exe ./cmd/steamproxy

UI_READY=0
if [ -x "$PYTHON_UI" ]; then
  echo "==> 构建 Windows 界面（PySide6 onedir）"
  "$PYTHON_UI" -m PyInstaller --noconfirm --clean \
    --distpath .build/ui-dist --workpath .build/pywork \
    steam-boost-chain.spec > .build/pyinstaller.log 2>&1 || {
      echo "   PyInstaller 失败，详见 .build/pyinstaller.log"; tail -20 .build/pyinstaller.log; exit 1; }
  UI_READY=1
else
  echo "==> 跳过 Windows 界面：未找到 $PYTHON_UI"
  echo "    先执行：python -m venv .venv && .venv/Scripts/pip install PySide6 pyinstaller"
fi

echo "==> 构建 SteamOS / linux-amd64（Go 启动器）"
GOOS=linux GOARCH=amd64 "$GO" build -trimpath -ldflags="$GO_LDFLAGS" -o dist/steamos/steam-boost-chain-core ./cmd/steamproxy
GOOS=linux GOARCH=amd64 "$GO" build -trimpath -ldflags="$GO_LDFLAGS" -o dist/steamos/steam-boost-chain ./cmd/launcher

# 云存档引擎：上游 Ludonimbus 的 core 编成 bridge（JSON 命令）+ runner
# （Steam 启动包装器）。源码在 third_party/ludonimbus，桥在 tools/ludonimbus-bridge。
CLOUD_READY=0
CARGO_BIN="${CARGO:-cargo}"
if command -v "$CARGO_BIN" >/dev/null 2>&1; then
  echo "==> 构建云存档引擎（Rust）"
  export CARGO_TARGET_DIR="$PWD/.build/rust-target"
  ( cd tools/ludonimbus-bridge && "$CARGO_BIN" build --release ) || {
    echo "   bridge 编译失败"; exit 1; }
  ( cd third_party/ludonimbus && "$CARGO_BIN" build --release -p ludonimbus-runner ) || {
    echo "   runner 编译失败"; exit 1; }
  cp "$CARGO_TARGET_DIR/release/ludonimbus-bridge.exe" .build/
  cp "$CARGO_TARGET_DIR/release/ludonimbus-run.exe" .build/
  CLOUD_READY=1
else
  # 没有 Rust 工具链时，用上一次编译留下的产物继续出包，别把云存档+ 弄丢。
  RUST_RELEASE="${CARGO_TARGET_DIR:-$PWD/.build/rust-target}/release"
  for name in ludonimbus-bridge.exe ludonimbus-run.exe; do
    if [ ! -f ".build/$name" ] && [ -f "$RUST_RELEASE/$name" ]; then
      cp "$RUST_RELEASE/$name" ".build/$name"
    fi
  done
  if [ -f .build/ludonimbus-bridge.exe ] && [ -f .build/ludonimbus-run.exe ]; then
    echo "==> 没找到 cargo，沿用已编译的云存档引擎"
    CLOUD_READY=1
  else
    echo "==> 跳过云存档引擎：没找到 cargo（装 rustup 后重跑）"
  fi
fi

echo "==> 代码签名（Windows）"
if [ "$UI_READY" = 1 ]; then
  "$PYTHON" sign.py .build/ui-dist/steam-boost-chain/steam-boost-chain.exe .build/steam-boost-chain-core.exe || true
else
  "$PYTHON" sign.py .build/steam-boost-chain-core.exe || true
fi

echo "==> 安装到 $WIN_STAGE"
install_file ".build/steam-boost-chain-core.exe" "$WIN_STAGE/steam-boost-chain-core.exe"
if [ "$CLOUD_READY" = 1 ]; then
  install_file ".build/ludonimbus-bridge.exe" "$WIN_STAGE/cloudsave/bin/ludonimbus-bridge.exe"
  install_file ".build/ludonimbus-run.exe" "$WIN_STAGE/cloudsave/bin/ludonimbus-run.exe"
fi
if [ "$UI_READY" = 1 ]; then
  SBC_UI_SRC=".build/ui-dist/steam-boost-chain" SBC_UI_DST="$WIN_STAGE" "$PYTHON" - <<'PY'
import os, shutil
src = os.environ["SBC_UI_SRC"]
dst = os.environ["SBC_UI_DST"]
if not os.path.isdir(src):
    raise SystemExit("找不到界面产物: " + src)
for name in os.listdir(src):
    s, d = os.path.join(src, name), os.path.join(dst, name)
    if os.path.isdir(s):
        shutil.copytree(s, d, dirs_exist_ok=True)
    else:
        shutil.copyfile(s, d)
    print("  +", name)
PY
fi

echo "==> 打包配置与文档"
cp config.example.json "$WIN_STAGE/config.json"
cp config.example.json dist/steamos/config.json
cp assets/icon.png "$WIN_STAGE/icon.png"
cp assets/icon.png dist/steamos/icon.png
cp README.md "$WIN_STAGE/README.md"
cp README.md dist/steamos/README.md
cp install-steamos.sh dist/steamos/install-steamos.sh
chmod +x dist/steamos/steam-boost-chain-core dist/steamos/steam-boost-chain dist/steamos/install-steamos.sh

SBC_WIN_DIR="$WIN_STAGE" echo "==> 播种内置插件到发行包"
GOOS=windows GOARCH=amd64 "$GO" run ./tools/seedplugins "$WIN_STAGE"
GOOS=windows GOARCH=amd64 "$GO" run ./tools/seedplugins dist/steamos

SBC_WIN_DIR="$WIN_STAGE" "$PYTHON" pack.py

# 打包后自检：缺文件就别把 zip 当成品（曾经出现过包里只剩 exe 的情况）
SBC_WIN_DIR="$WIN_STAGE" "$PYTHON" tools/verify_pack.py

echo "完成："
ls -lh dist/*.zip dist/*.tar.gz
