"""Steam Boost Chain 启动器（PySide6 原生界面）。

界面只负责展示与写入配置；代理与规则由 Go 核心进程完成。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QTimer, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from sbs import paths, utils
from sbs.context import AppContext
from sbs.icons import app_icon
from sbs.window import MainWindow


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("-autostart", "--autostart", action="store_true",
                        help="开机自启：只驻留托盘，不显示窗口")
    parser.add_argument("--no-system-proxy", action="store_true",
                        help="不修改系统代理设置（排错用）")
    parser.add_argument("--verbose", action="store_true", help="同时把日志打到标准输出")
    parser.add_argument("--screenshot", default="", help="截图到指定路径后退出（自检用）")
    parser.add_argument("--page", default="overview", help="截图时显示的页面")
    parser.add_argument("--size", default="1280x720", help="截图时的窗口尺寸")
    args, _unknown = parser.parse_known_args(argv)
    return args


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _parse_args(argv)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(paths.APP_ID)
    app.setOrganizationName(paths.APP_ID)
    app.setDesktopFileName(paths.APP_ID)
    app.setFont(QFont("Segoe UI", 9))
    icon = app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    utils.setup_logging(args.verbose)
    utils.log().info("启动 %s %s", paths.APP_NAME, paths.APP_VERSION)
    # 上次覆盖安装留下的 .old（旧进程占用时只能改名）：旧进程退出后就能删掉。
    stale = paths.clean_update_backups()
    if stale:
        utils.log().info("清理旧版本文件：%d 个", stale)

    root = paths.app_root()
    lock = QLockFile(str(Path(root) / ".launcher.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(200):
        QMessageBox.information(None, paths.APP_NAME, "程序已经在运行，请在系统托盘里查看。")
        return 0

    ctx = AppContext(root, skip_system_proxy=args.no_system_proxy)
    if not ctx.boot():
        QMessageBox.critical(
            None, paths.APP_NAME,
            "核心代理启动失败。\n\n请确认 steam-boost-chain-core 与本程序在同一目录，"
            f"详细日志见：\n{root / 'logs' / 'launcher.log'}")
        return 1

    window = MainWindow(ctx, start_hidden=args.autostart)
    window.show()

    if args.screenshot:
        try:
            width, height = (int(x) for x in args.size.lower().split("x"))
            window.resize(width, height)
        except ValueError:
            pass
        window.switch(args.page)
        target = Path(args.screenshot)
        target.parent.mkdir(parents=True, exist_ok=True)

        def capture() -> None:
            ok = window.grab().save(str(target))
            utils.log().info("截图%s: %s", "已保存" if ok else "保存失败", target)
            window.quit_app()

        QTimer.singleShot(1600, capture)

    code = app.exec()
    lock.unlock()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
