#!/usr/bin/env bash
# 同步上游 Ludonimbus 引擎源码。
#
# 用法：
#   tools/update-ludonimbus.sh              # 跟 main
#   tools/update-ludonimbus.sh v0.6.0       # 跟某个 tag / 分支
#
# 为什么这样做：third_party/ludonimbus 里**不放任何我们的改动**，所以更新
# 就是整目录覆盖，不会出现合并冲突。我们自己的代码（JSON 桥）在
# tools/ludonimbus-bridge/，不在覆盖范围内。
#
# 只拉构建引擎需要的路径。website / 文档 / Tauri 前端（app 下除 src-tauri
# 以外的部分）不拉，省 20MB 且与引擎无关。

set -euo pipefail

REPO="${LUDONIMBUS_REPO:-https://github.com/Shupian0510/Ludonimbus.git}"
REF="${1:-main}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/third_party/ludonimbus"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "==> 拉取 $REPO ($REF)"
git clone --depth 1 --branch "$REF" --filter=blob:none --sparse "$REPO" "$TMP/src" >/dev/null
(
  cd "$TMP/src"
  git sparse-checkout set crates adapters app/src-tauri >/dev/null
)
COMMIT="$(git -C "$TMP/src" rev-parse HEAD)"
SUBJECT="$(git -C "$TMP/src" log -1 --format='%cs %s')"

mkdir -p "$DEST"
echo "==> 覆盖引擎目录"
for p in crates adapters app/src-tauri; do
  rm -rf "$DEST/$p"
  mkdir -p "$DEST/$(dirname "$p")"
  cp -r "$TMP/src/$p" "$DEST/$p"
done

echo "==> 覆盖清单与许可证"
for f in Cargo.toml Cargo.lock LICENSE README.md README.zh-CN.md CHANGELOG.md .cargo .gitattributes; do
  if [ -e "$TMP/src/$f" ]; then
    rm -rf "$DEST/$f"
    cp -r "$TMP/src/$f" "$DEST/$f"
  fi
done

cat > "$DEST/UPSTREAM.md" <<EOF
# 上游源码（只读）

- 来源：$REPO
- 提交：\`$COMMIT\`
- 提交时间：$SUBJECT
- 同步时间：$(date '+%Y-%m-%d %H:%M')

**这个目录里的文件不要改。** 我们的桥接代码在 \`tools/ludonimbus-bridge/\`，
通过 path 依赖引用 \`crates/core\`。更新时整个目录被覆盖，任何本地修改都会丢。

更新：

\`\`\`bash
tools/update-ludonimbus.sh          # 跟 main
tools/update-ludonimbus.sh v0.6.0   # 跟 tag
\`\`\`

只同步了构建引擎需要的路径：\`crates/\`、\`adapters/\`、\`app/src-tauri/\`
（上游 workspace 的 members 里有它，缺了会导致 workspace 解析失败）、
\`Cargo.toml\`、\`Cargo.lock\`、许可证与说明。website、文档、Tauri 前端
源码不在其中。
EOF

echo "==> 已更新到 $COMMIT"
echo "    下一步：cd tools/ludonimbus-bridge && cargo build --release"
