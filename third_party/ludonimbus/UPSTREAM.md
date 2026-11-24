# 上游源码（只读）

- 来源：https://github.com/Shupian0510/Ludonimbus
- 提交：`de2f37d84e59b85c98a9d9bbd382ee721ca37668`
- 提交时间：2026-11-24 Merge game backup: back up games as parts, find game files named in settings, leave out what launchers build
- 同步时间：2026-11-25

**这个目录里的文件不要改。** 我们的桥接代码在 `tools/ludonimbus-bridge/`，
通过 path 依赖引用 `crates/core`。更新时整个目录被覆盖，任何本地修改都会丢。

更新：

```bash
tools/update-ludonimbus.sh          # 跟 main
tools/update-ludonimbus.sh v0.6.0   # 跟 tag
```

只同步了构建引擎需要的路径：`crates/`、`adapters/`、`app/src-tauri/`
（上游 workspace 的 members 里有它，缺了会导致 workspace 解析失败）、
`Cargo.toml`、`Cargo.lock`、许可证与说明。website、文档、Tauri 前端
源码不在其中。

## 为什么保留 `app/src-tauri`

上游根 `Cargo.toml` 的 `members` 包含 `app/src-tauri`。如果这个目录不存在，
cargo 在解析 workspace 时会直接报错，连 `crates/core` 都用不了。所以保留它
的 Cargo.toml 与 Rust 源码（约 430KB），但**不构建**：我们只编
`ludonimbus-cli` / `ludonimbus-runner` 与自家的 bridge。

## 编译产物

- `ludonimbus-bridge.exe`：`tools/ludonimbus-bridge`（我们写的 JSON 命令桥）
- `ludonimbus-run.exe`：`crates/runner`（上游的 Steam 启动包装器）

两个 exe 都会放进发行包的 `cloudsave/bin/`。
