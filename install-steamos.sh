#!/usr/bin/env bash
# SteamOS 3 / Linux 桌面模式安装脚本（不需要 root）
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DST="$HOME/.local/share/steam-boost-chain"
mkdir -p "$DST" "$HOME/.local/bin" "$HOME/.local/share/applications"

cp -f "$SRC/steam-boost-chain-core" "$SRC/steam-boost-chain" "$SRC/config.json" "$DST/"
chmod +x "$DST/steam-boost-chain-core" "$DST/steam-boost-chain"

cat > "$HOME/.local/bin/steam-boost-chain" <<EOF
#!/usr/bin/env bash
exec "$DST/steam-boost-chain" -config "$DST/config.json" "\$@"
EOF
chmod +x "$HOME/.local/bin/steam-boost-chain"

cat > "$HOME/.local/share/applications/steam-boost-chain.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Steam Boost Chain
Comment=Steam 网页走代理，下载保持直连
Exec=$HOME/.local/bin/steam-boost-chain
Terminal=true
Categories=Game;Network;
EOF

echo "已安装到 $DST"
echo "命令：$HOME/.local/bin/steam-boost-chain"
echo "游戏模式：在桌面模式把 Steam Boost Chain 添加为非 Steam 游戏即可。"
echo "首次运行会生成 $DST/config.json，请填写 upstream 后启动。"
