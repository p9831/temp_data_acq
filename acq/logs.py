from __future__ import annotations
import logging
import logging.handlers
import os
import sys
import tempfile
import threading
from pathlib import Path


_LOG_PATH: str | None = None


_HANDLER: logging.Handler | None = None


_STREAM: logging.Handler | None = None


_LOCK = threading.Lock()


def default_log_path() -> str:
    """默认日志路径；可用环境变量 ``ACQ_LOG`` 覆盖。"""
    env = os.environ.get("ACQ_LOG")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(
            str(Path.home()), "AppData", "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(
            str(Path.home()), ".local", "state")
    return os.path.join(base, "acq", "logs", "acq.log")


def _try_open(candidate: str) -> tuple[str, logging.Handler] | None:
    """以 0700 目录 / 0600 文件打开日志；失败返回 None。"""
    try:
        directory = os.path.dirname(candidate)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
        fd = os.open(candidate, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            os.chmod(candidate, 0o600)
        except OSError:
            pass
        handler = logging.handlers.RotatingFileHandler(
            candidate, maxBytes=5 * 1024 * 1024, backupCount=5,
            encoding="utf-8")
        return candidate, handler
    except OSError:
        return None


def _open_file_handler(path: str | None) -> tuple[str | None, logging.Handler | None]:
    """主路径不可写时退回每用户私有临时目录（mkdtemp = 0700）。"""
    candidates: list[str] = []
    if path:
        candidates.append(os.path.abspath(os.path.expanduser(path)))
    candidates.append(default_log_path())
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        opened = _try_open(candidate)
        if opened is not None:
            return opened
    try:
        fallback = os.path.join(tempfile.mkdtemp(prefix="acq-logs-"), "acq.log")
        opened = _try_open(fallback)
        if opened is not None:
            return opened
    except OSError:
        pass
    return None, None


def setup_logging(path: str | None = None, *, level: int = logging.INFO,
                  force: bool = False) -> str | None:
    """配置根日志；重复调用默认复用已有 handler，``force=True`` 时重建。"""
    global _LOG_PATH, _HANDLER, _STREAM
    if not force and _HANDLER is not None:
        return _LOG_PATH
    target, file_handler = _open_file_handler(path)
    with _LOCK:
        root = logging.getLogger()
        root.setLevel(level)
        for handler in (_HANDLER, _STREAM):
            if handler is None:
                continue
            try:
                root.removeHandler(handler)
                handler.close()
            except Exception:  # noqa: BLE001
                pass
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s")
        if file_handler is not None:
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        stream_handler = logging.StreamHandler(stream=sys.stderr)
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)
        _HANDLER = file_handler
        _STREAM = stream_handler
        _LOG_PATH = target
    return target


def close_logging() -> None:
    """测试/退出时移除本模块添加的 handler。"""
    global _HANDLER, _STREAM
    root = logging.getLogger()
    with _LOCK:
        for handler in (_HANDLER, _STREAM):
            if handler is None:
                continue
            try:
                root.removeHandler(handler)
                handler.close()
            except Exception:  # noqa: BLE001
                pass
        _HANDLER = None
        _STREAM = None


def install_exception_hooks() -> None:
    """把未捕获的 Python/线程异常写入日志，而不是只剩终端回滚。"""
    logger = logging.getLogger("acq.uncaught")
    previous_sys = sys.excepthook
    if not getattr(previous_sys, "_acq_installed", False):
        def sys_hook(exc_type, exc, tb):
            logger.critical("未捕获异常", exc_info=(exc_type, exc, tb))
            try:
                previous_sys(exc_type, exc, tb)
            except Exception:  # noqa: BLE001
                pass
        sys_hook._acq_installed = True  # type: ignore[attr-defined]
        sys.excepthook = sys_hook

    previous_thread = threading.excepthook
    if not getattr(previous_thread, "_acq_installed", False):
        def thread_hook(args):
            thread_name = getattr(getattr(args, "thread", None), "name", "?")
            logger.critical(
                "线程未捕获异常：%s", thread_name,
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
            try:
                previous_thread(args)
            except Exception:  # noqa: BLE001
                pass
        thread_hook._acq_installed = True  # type: ignore[attr-defined]
        threading.excepthook = thread_hook
