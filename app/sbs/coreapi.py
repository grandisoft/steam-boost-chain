"""核心进程管理与控制 API 客户端。

Go 写的核心（steam-boost-chain-core）负责真正的代理与规则引擎，对外暴露
127.0.0.1:18889 的 HTTP 控制接口；界面只做展示与写入，所有请求都异步执行，
主线程永远不阻塞。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import utils

CREATE_NO_WINDOW = 0x08000000

# 控制接口里会让配置变更的写入类请求超时放宽一点
TIMEOUT = 4.0


def _request(control: str, method: str, path: str, payload=None, timeout=TIMEOUT):
    url = f"http://{control}{path}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body.decode("utf-8")) if body else {}


class CoreClient(QObject):
    """带信号回调的异步客户端：结果回到 UI 线程。"""

    updated = Signal(str, object)  # (kind, payload)
    failed = Signal(str, str)  # (kind, message)

    def __init__(self, control: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.control = control
        self._inflight: set[str] = set()

    # --- 内部 -------------------------------------------------------
    def _start(self, kind: str, method: str, path: str, payload) -> bool:
        if kind in self._inflight:
            return False
        self._inflight.add(kind)
        utils.submit(self._run, kind, method, path, payload)
        return True

    def _run(self, kind: str, method: str, path: str, payload) -> None:
        try:
            result = _request(self.control, method, path, payload)
        except urllib.error.HTTPError as exc:
            self.failed.emit(kind, f"HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001 - 网络/解析异常都反馈到界面
            self.failed.emit(kind, str(exc))
        else:
            self.updated.emit(kind, result)
        finally:
            self._inflight.discard(kind)

    # --- 对外 -------------------------------------------------------
    def get(self, kind: str, path: str) -> bool:
        return self._start(kind, "GET", path, None)

    def put(self, kind: str, path: str, payload) -> bool:
        return self._start(kind, "PUT", path, payload)

    def post(self, kind: str, path: str, payload) -> bool:
        return self._start(kind, "POST", path, payload)


class CoreProcess:
    def __init__(self, exe: Path, config: Path) -> None:
        self.exe = exe
        self.config = config
        self._proc: subprocess.Popen | None = None
        self._log = None

    def start(self) -> None:
        if self.alive():
            return
        flags = CREATE_NO_WINDOW if os.name == "nt" else 0
        self._log = open(self.config.parent / "logs" / "core-stdout.log", "ab", buffering=0)
        self._proc = subprocess.Popen(
            [str(self.exe), "-config", str(self.config)],
            stdout=self._log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )
        utils.log().info("核心已启动 pid=%s", self._proc.pid)

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
            utils.log().info("核心已停止")
        if self._log:
            try:
                self._log.close()
            except OSError:
                pass
            self._log = None

    def alive(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)


def wait_healthy(control: str, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://{control}/api/health", timeout=0.6
            ) as resp:
                if resp.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.15)
    return False
