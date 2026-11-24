//! SteamBoostChain 与 Ludonimbus 引擎之间的桥。
//!
//! 这个 crate **不属于**上游 workspace：它只通过 path 依赖引用
//! `third_party/ludonimbus/crates/core`，所以上游目录保持原样，
//! `tools/update-ludonimbus.sh` 可以直接覆盖同步，不会产生合并冲突。
//!
//! 所有命令都往 stdout 打一行 JSON：`{"ok":true,"data":...}` 或
//! `{"ok":false,"error":"..."}`，界面按这个契约解析，不解析人类可读文本。

use anyhow::{anyhow, Context, Result};
use clap::{Parser, Subcommand};
use ludonimbus_core::config::{self, AppConfig, CloudConfig};
use ludonimbus_core::snapshot::{self, Trigger};
use ludonimbus_core::sync::{self, Resolution};
use ludonimbus_core::{cloud, discover, games, paths, state, steam};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::time::Duration;

#[derive(Parser)]
#[command(name = "ludonimbus-bridge", version, about = "Ludonimbus 引擎桥（JSON）")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// 引擎与配置总览：不联网、不扫盘，界面首屏用
    Status,
    /// 单个游戏：本地存档清单 + 云端版本历史
    Detail {
        key: String,
        #[arg(long)]
        no_cloud: bool,
    },
    /// 扫描本机可添加的游戏
    Discover {
        #[arg(long)]
        folder: Option<PathBuf>,
        #[arg(long)]
        ludusavi: bool,
    },
    /// 添加 discover 结果里的一个
    AddFound {
        id: String,
        #[arg(long)]
        name: Option<String>,
        #[arg(long = "save")]
        saves: Vec<String>,
        #[arg(long)]
        folder: Option<PathBuf>,
    },
    /// 手动添加（指定名字与存档位置）
    AddCustom {
        name: String,
        #[arg(long)]
        exe: Option<PathBuf>,
        #[arg(long = "save")]
        saves: Vec<String>,
        #[arg(long)]
        ludusavi: Option<String>,
    },
    Remove {
        key: String,
    },
    /// 改一个游戏的自动同步 / 程序路径 / 名字
    Set {
        key: String,
        #[arg(long)]
        auto_sync: Option<bool>,
        #[arg(long)]
        exe: Option<PathBuf>,
        #[arg(long)]
        name: Option<String>,
    },
    /// 立即同步
    Sync {
        key: String,
        #[arg(long, conflicts_with = "cloud")]
        local: bool,
        #[arg(long)]
        cloud: bool,
    },
    /// 手动存一版（永久保留）
    Backup {
        key: String,
        #[arg(long, short, default_value = "")]
        message: String,
    },
    Snapshots {
        key: String,
    },
    Restore {
        key: String,
        id: String,
    },
    /// 只扫本地存档，不联网
    Scan {
        key: String,
    },
    Steam {
        #[command(subcommand)]
        cmd: SteamCmd,
    },
    Cloud {
        #[command(subcommand)]
        cmd: CloudCmd,
    },
    Paths,
    /// 自检：数据目录可写、包装器在位、Steam 能不能找到
    Doctor,
}

#[derive(Subcommand)]
enum SteamCmd {
    Health,
    Accounts,
    Shortcuts {
        #[arg(long)]
        account: Option<String>,
    },
    /// 让 Steam 快捷方式改走 ludonimbus-run（启动前拉、退出后传）
    Enable {
        key: String,
    },
    /// 恢复成直接启动游戏
    Disable {
        key: String,
    },
    Repair {
        key: String,
    },
}

#[derive(Subcommand)]
enum CloudCmd {
    Info,
    /// 用一个文件夹当云端（NAS、U 盘、OneDrive 同步目录…）
    Folder {
        path: PathBuf,
    },
    Webdav {
        url: String,
        #[arg(long, default_value = "")]
        user: String,
        #[arg(long, default_value = "")]
        password: String,
        #[arg(long, default_value = "Ludonimbus")]
        folder: String,
    },
    S3 {
        endpoint: String,
        #[arg(long, default_value = "")]
        region: String,
        bucket: String,
        #[arg(long, default_value = "Ludonimbus")]
        prefix: String,
        #[arg(long)]
        access_key: String,
        #[arg(long, default_value = "")]
        secret_key: String,
        #[arg(long)]
        path_style: bool,
    },
    Disconnect,
}

fn main() {
    let cli = Cli::parse();
    match run(cli.cmd) {
        Ok(v) => println!("{}", json!({ "ok": true, "data": v })),
        Err(e) => {
            println!("{}", json!({ "ok": false, "error": format!("{e:#}") }));
            std::process::exit(1);
        }
    }
}

fn run(cmd: Cmd) -> Result<Value> {
    match cmd {
        Cmd::Status => status(),
        Cmd::Detail { key, no_cloud } => detail(&key, no_cloud),
        Cmd::Discover { folder, ludusavi } => discover_cmd(folder, ludusavi),
        Cmd::AddFound { id, name, saves, folder } => add_found(&id, name, saves, folder),
        Cmd::AddCustom { name, exe, saves, ludusavi } => {
            let g = games::add_custom(&name, exe, saves, ludusavi, None)?;
            Ok(json!(g))
        }
        Cmd::Remove { key } => {
            games::remove(&key)?;
            Ok(json!({ "removed": key }))
        }
        Cmd::Set { key, auto_sync, exe, name } => {
            let g = games::update_game(&key, |g| {
                if let Some(b) = auto_sync {
                    g.auto_sync = b;
                }
                if let Some(p) = &exe {
                    g.exe = Some(p.clone());
                }
                if let Some(n) = &name {
                    if !n.trim().is_empty() {
                        g.name = n.trim().to_string();
                    }
                }
                Ok(())
            })?;
            Ok(json!(g))
        }
        Cmd::Sync { key, local, cloud: use_cloud } => {
            let ctx = sync::Ctx::load()?;
            let g = ctx.game(&key)?;
            let res = if local {
                Resolution::UseLocal
            } else if use_cloud {
                Resolution::UseCloud
            } else {
                Resolution::Auto
            };
            let out = sync::sync(&ctx, &g, res, Trigger::SyncNow)?;
            Ok(json!(out))
        }
        Cmd::Backup { key, message } => {
            let ctx = sync::Ctx::load()?;
            let g = ctx.game(&key)?;
            let out = sync::backup_now(&ctx, &g, &message)?;
            Ok(json!(out))
        }
        Cmd::Snapshots { key } => snapshots(&key),
        Cmd::Restore { key, id } => {
            let ctx = sync::Ctx::load()?;
            let g = ctx.game(&key)?;
            let out = sync::restore(&ctx, &g, &id)?;
            Ok(json!(out))
        }
        Cmd::Scan { key } => scan(&key),
        Cmd::Steam { cmd } => steam_cmd(cmd),
        Cmd::Cloud { cmd } => cloud_cmd(cmd),
        Cmd::Paths => Ok(json!({
            "dataDir": paths::data_dir().display().to_string(),
            "config": paths::config_file().display().to_string(),
            "state": paths::state_file().display().to_string(),
            "runner": paths::runner_exe().display().to_string(),
            "logs": paths::logs_dir().display().to_string(),
            "backups": paths::local_backups_dir().display().to_string(),
        })),
        Cmd::Doctor => doctor(),
    }
}

// ---------------------------------------------------------------- 状态

fn status() -> Result<Value> {
    let cfg = config::load()?;
    let st = state::load();
    Ok(json!({
        "engine": {
            "version": ludonimbus_core::APP_VERSION,
            "dataDir": paths::data_dir().display().to_string(),
            "runner": paths::runner_exe().display().to_string(),
        },
        "device": cfg.device,
        "cloud": {
            "kind": cloud::kind_id(&cfg.cloud),
            "name": cloud::kind_name(&cfg.cloud),
            "config": cfg.cloud,
        },
        "steam": {
            "root": steam::root(&cfg).map(|p| p.display().to_string()),
            "account": cfg.steam.account,
        },
        "games": game_rows(&cfg, &st),
    }))
}

fn game_rows(cfg: &AppConfig, st: &state::State) -> Vec<Value> {
    cfg.games
        .iter()
        .map(|g| {
            let gs = st.games.get(&g.key);
            let conflict = gs.and_then(|s| s.conflict.as_ref()).map(|c| {
                json!({
                    "cloudDevice": c.cloud_device,
                    "cloudCreatedAt": c.cloud_created_at,
                    "cloudId": c.cloud_id,
                    "detectedAt": c.detected_at,
                })
            });
            json!({
                "key": g.key,
                "name": g.name,
                "exe": g.exe.as_ref().map(|p| p.display().to_string()),
                "adapter": g.adapter,
                "saves": g.saves,
                "autoSync": g.auto_sync,
                "steam": g.steam.as_ref().map(|l| json!({
                    "account": l.account,
                    "appid": l.appid,
                    "enabled": l.enabled,
                    "created": l.created,
                })),
                "steamHealth": steam::health(cfg, g),
                "lastSyncAt": gs.and_then(|s| s.last_sync_at),
                "lastSyncedDevice": gs.and_then(|s| s.last_synced_device.clone()),
                "pending": gs.map(|s| s.pending.len()).unwrap_or(0),
                "conflict": conflict,
                "error": gs.and_then(|s| s.last_error.clone()),
            })
        })
        .collect()
}

fn detail(key: &str, no_cloud: bool) -> Result<Value> {
    let cfg = config::load()?;
    let g = cfg.require_game(key)?.clone();
    let local = snapshot::local_state(&g)?;
    let mut out = json!({
        "key": g.key,
        "name": g.name,
        "files": local.files.iter().map(|f| json!({
            "path": f.logical,
            "size": f.size,
            "mtime": f.mtime,
        })).collect::<Vec<_>>(),
        "totalSize": local.total_size,
        "hash": local.hash,
        "roots": local.roots.iter()
            .map(|(k, v)| (k.clone(), v.display().to_string()))
            .collect::<std::collections::BTreeMap<_, _>>(),
    });
    if !no_cloud {
        let ctx = sync::Ctx::from_config(cfg.clone());
        match ctx.cloud() {
            Ok(c) => {
                let list = c.list_snapshots(key)?;
                let head = sync::mainline_head(&list).map(|h| h.id);
                out["snapshots"] = json!(list);
                out["head"] = json!(head);
            }
            Err(e) => out["cloudError"] = json!(format!("{e:#}")),
        }
    }
    Ok(out)
}

fn scan(key: &str) -> Result<Value> {
    let cfg = config::load()?;
    let g = cfg.require_game(key)?.clone();
    let local = snapshot::local_state(&g)?;
    Ok(json!({
        "files": local.files.iter().map(|f| json!({
            "path": f.logical,
            "size": f.size,
            "mtime": f.mtime,
        })).collect::<Vec<_>>(),
        "totalSize": local.total_size,
        "hash": local.hash,
        "roots": local.roots.iter()
            .map(|(k, v)| (k.clone(), v.display().to_string()))
            .collect::<std::collections::BTreeMap<_, _>>(),
    }))
}

fn snapshots(key: &str) -> Result<Value> {
    let ctx = sync::Ctx::load()?;
    let cloud = ctx.cloud()?;
    let list = cloud.list_snapshots(key)?;
    let head = sync::mainline_head(&list).map(|h| h.id);
    Ok(json!({
        "kind": cloud.kind(),
        "snapshots": list,
        "head": head,
    }))
}

// ---------------------------------------------------------------- 发现 / 添加

fn discover_cmd(folder: Option<PathBuf>, ludusavi: bool) -> Result<Value> {
    let cfg = config::load()?;
    let mut list = discover::quick(&cfg);
    if let Some(dir) = folder {
        list.extend(discover::folder_scan(&cfg, &dir));
    }
    if ludusavi {
        list.extend(discover::ludusavi_scan(&cfg)?);
    }
    discover::mark_added(&cfg, &mut list);
    Ok(json!({
        "games": list,
        "total": list.len(),
        "steamRoot": steam::root(&cfg).map(|p| p.display().to_string()),
    }))
}

fn add_found(
    id: &str,
    name: Option<String>,
    saves: Vec<String>,
    folder: Option<PathBuf>,
) -> Result<Value> {
    let cfg = config::load()?;
    let mut list = discover::quick(&cfg);
    if let Some(dir) = &folder {
        list.extend(discover::folder_scan(&cfg, dir));
    }
    let found = list
        .into_iter()
        .find(|f| f.id == id)
        .ok_or_else(|| anyhow!("没找到这个扫描结果（可能程序路径变了），重新扫描一次再试"))?;
    let g = games::add_found(
        &found,
        games::FoundChoice {
            name: name.unwrap_or_default(),
            saves,
            ludusavi_title: None,
            exe: None,
        },
    )?;
    Ok(json!(g))
}

// ---------------------------------------------------------------- Steam

fn steam_cmd(cmd: SteamCmd) -> Result<Value> {
    match cmd {
        SteamCmd::Health => {
            let cfg = config::load()?;
            let rows: Vec<Value> = cfg
                .games
                .iter()
                .map(|g| {
                    json!({
                        "key": g.key,
                        "name": g.name,
                        "health": steam::health(&cfg, g),
                    })
                })
                .collect();
            Ok(json!(rows))
        }
        SteamCmd::Accounts => {
            let cfg = config::load()?;
            let root = steam::root(&cfg).context("没有找到 Steam")?;
            let list = steam::accounts(&root);
            let default = steam::default_account(&cfg, &root);
            Ok(json!({
                "root": root.display().to_string(),
                "accounts": list,
                "default": default,
            }))
        }
        SteamCmd::Shortcuts { account } => {
            let cfg = config::load()?;
            let root = steam::root(&cfg).context("没有找到 Steam")?;
            let account = match account {
                Some(a) => a,
                None => steam::default_account(&cfg, &root)
                    .ok_or_else(|| anyhow!("没有找到 Steam 账号"))?,
            };
            let list = games::shortcut_candidates(&cfg, &account)?;
            Ok(json!({ "account": account, "shortcuts": list }))
        }
        SteamCmd::Enable { key } => {
            games::steam_enable(&key)?;
            Ok(json!({ "key": key, "enabled": true }))
        }
        SteamCmd::Disable { key } => {
            games::steam_disable(&key)?;
            Ok(json!({ "key": key, "enabled": false }))
        }
        SteamCmd::Repair { key } => {
            games::steam_repair(&key)?;
            Ok(json!({ "key": key, "repaired": true }))
        }
    }
}

// ---------------------------------------------------------------- 云盘

fn cloud_cmd(cmd: CloudCmd) -> Result<Value> {
    match cmd {
        CloudCmd::Info => {
            let ctx = sync::Ctx::load()?;
            let cloud = ctx.cloud()?;
            let account = cloud.account()?;
            Ok(json!({ "kind": cloud.kind(), "account": account }))
        }
        CloudCmd::Folder { path } => {
            std::fs::create_dir_all(&path)
                .with_context(|| format!("创建文件夹失败：{}", path.display()))?;
            cloud::switch_to(CloudConfig::LocalFolder { path: path.clone() }, None)?;
            Ok(json!({ "kind": "localFolder", "path": path.display().to_string() }))
        }
        CloudCmd::Webdav { url, user, password, folder } => {
            let cfg = config::load()?;
            let timeout = cloud::timeout(&cfg).max(Duration::from_secs(15));
            let c = CloudConfig::WebDav {
                url,
                username: user,
                folder,
            };
            let account = cloud::probe(&c, Some(password.as_str()), timeout)
                .context("连不上这个 WebDAV，检查地址、用户名和密码")?;
            cloud::switch_to(c, Some(password.as_str()))?;
            Ok(json!({ "kind": "webDav", "account": account }))
        }
        CloudCmd::S3 {
            endpoint,
            region,
            bucket,
            prefix,
            access_key,
            secret_key,
            path_style,
        } => {
            let cfg = config::load()?;
            let timeout = cloud::timeout(&cfg).max(Duration::from_secs(15));
            let c = CloudConfig::S3 {
                endpoint,
                region,
                bucket,
                prefix,
                access_key_id: access_key,
                path_style,
            };
            let account = cloud::probe(&c, Some(secret_key.as_str()), timeout)
                .context("连不上这个 S3，检查地址、Bucket 与密钥")?;
            cloud::switch_to(c, Some(secret_key.as_str()))?;
            Ok(json!({ "kind": "s3", "account": account }))
        }
        CloudCmd::Disconnect => {
            cloud::disconnect()?;
            Ok(json!({ "disconnected": true }))
        }
    }
}

// ---------------------------------------------------------------- 自检

fn doctor() -> Result<Value> {
    let cfg = config::load()?;
    let data_dir = paths::data_dir();
    let mut checks = Vec::new();

    let wrote = std::fs::create_dir_all(&data_dir)
        .and_then(|_| {
            let probe = data_dir.join(".sbc-write-test");
            std::fs::write(&probe, b"ok")?;
            std::fs::remove_file(&probe)
        })
        .is_ok();
    checks.push(json!({
        "name": "dataDirWritable",
        "ok": wrote,
        "detail": data_dir.display().to_string(),
    }));

    let runner = paths::runner_exe();
    checks.push(json!({
        "name": "runnerPresent",
        "ok": runner.is_file(),
        "detail": runner.display().to_string(),
    }));

    let root = steam::root(&cfg);
    checks.push(json!({
        "name": "steamFound",
        "ok": root.is_some(),
        "detail": root.as_ref().map(|p| p.display().to_string()).unwrap_or_default(),
    }));

    let cloud_kind = cloud::kind_id(&cfg.cloud);
    Ok(json!({
        "checks": checks,
        "ok": checks.iter().all(|c| c["ok"] == json!(true)),
        "engine": ludonimbus_core::APP_VERSION,
        "cloudKind": cloud_kind,
    }))
}
