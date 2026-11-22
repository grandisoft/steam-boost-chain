"""小工具：日志、格式化、后台线程。

UI 线程里只做绘制，所有 HTTP 与进程操作都丢到线程池，避免界面卡顿——
这正是换掉浏览器方案的主要原因之一。
"""

from __future__ import annotations

import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import paths

_log = logging.getLogger("sbc")


def setup_logging(verbose: bool = False) -> None:
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = []
    try:
        handlers.append(
            logging.FileHandler(paths.logs_dir() / "launcher.log", encoding="utf-8")
        )
    except OSError:
        pass
    if verbose or not getattr(sys, "frozen", False):
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers or [logging.NullHandler()],
        force=True,
    )


def log() -> logging.Logger:
    return _log


_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sbc-io")


def submit(fn, *args, **kwargs):
    return _executor.submit(fn, *args, **kwargs)


def fmt_bytes(n: int | float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_duration(ms: int | float) -> str:
    minutes = int((ms or 0) / 60000)
    if minutes < 60:
        return f"{minutes} 分"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分"


def clamp_text(value: str, limit: int = 90) -> str:
    value = value or ""
    return value if len(value) <= limit else value[: limit - 1] + "…"
