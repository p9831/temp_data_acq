"""通用工具：时间表示、原子写、哈希、命名清理、磁盘与版本信息。

时间约定（与需求 7、11 一致）：

- ``*_monotonic``：``time.monotonic()``，只用于本次进程运行内排序/延迟分析，
  **不能**跨进程重启当绝对时间；
- ``*_wall``：Unix 时间戳（秒）；
- ``*_wall_iso``：带本机时区偏移的 ISO8601 字符串（例如 ``2026-11-03T04:39:49.123-08:00``），
  用于人工阅读和跨进程对齐；
- 所有元数据同时保留墙钟与单调时间，避免把单调时间误当绝对时间。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from typing import Any, Iterable

_FFMPEG_VERSION_CACHE: str | None = None


# --------------------------------------------------------------------------- 时间
def monotonic() -> float:
    return time.monotonic()


def wall_now() -> float:
    return time.time()


def wall_iso(ts: float | None = None) -> str:
    """Unix 时间戳 → 带时区偏移的 ISO8601（毫秒精度）。"""
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def local_date(when: float | None = None) -> str:
    return time.strftime("%Y%m%d", time.localtime(wall_now() if when is None else when))


def local_time(when: float | None = None) -> str:
    return time.strftime("%H%M%S", time.localtime(wall_now() if when is None else when))


def timezone_name() -> str:
    """本机时区名（优先 IANA 名，取不到时用 UTC 偏移）。"""
    try:
        from datetime import datetime as _dt

        name = _dt.now().astimezone().tzinfo
        key = getattr(name, "key", None)
        if key:
            return str(key)
        return _dt.now().astimezone().strftime("UTC%z")
    except Exception:  # noqa: BLE001
        return "unknown"


# --------------------------------------------------------------------------- 文件
def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def fsync_dir(path: str) -> None:
    """尽力 fsync 目录项（Windows 上忽略不支持）。"""
    try:
        fd = os.open(path, os.O_RDONLY)
    except (OSError, AttributeError):
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def atomic_write_text(path: str, text: str, *, encoding: str = "utf-8") -> None:
    """同目录临时文件 + fsync + os.replace，避免留下半个文件。"""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    ensure_dir(directory)
    tmp = os.path.join(directory, f".tmp-{os.getpid()}-{int(time.time() * 1e6) % 1000000}-{_rand_token()}")
    with open(tmp, "w", encoding=encoding, newline="") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    fsync_dir(directory)


def atomic_write_json(path: str, obj: Any, *, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent, default=_json_default) + "\n")


def read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def append_line_fsync(path: str, line: str, *, encoding: str = "utf-8") -> None:
    """向 JSONL / 日志追加一行并 fsync；文件不存在时自动创建目录。"""
    ensure_dir(os.path.dirname(os.path.abspath(path)) or ".")
    with open(path, "a", encoding=encoding, newline="") as fh:
        fh.write(line)
        if not line.endswith("\n"):
            fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())


def write_csv_atomic(path: str, header: Iterable[str], rows: Iterable[Iterable[Any]],
                     *, encoding: str = "utf-8-sig") -> None:
    """一次性写 CSV（先写临时文件再原子替换）。"""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(header))
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    atomic_write_text(path, buf.getvalue(), encoding=encoding)


def append_csv_row(path: str, header: Iterable[str], row: Iterable[Any],
                   *, encoding: str = "utf-8-sig") -> None:
    """追加一行 CSV；首次创建时写入表头。调用方负责同一文件的串行化。"""
    import csv
    import io

    header = list(header)
    ensure_dir(os.path.dirname(os.path.abspath(path)) or ".")
    exists = os.path.exists(path) and os.path.getsize(path) > 0
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    if not exists:
        writer.writerow(header)
    writer.writerow(["" if v is None else v for v in row])
    mode = "a"
    with open(path, mode, encoding=encoding, newline="") as fh:
        fh.write(buf.getvalue())
        fh.flush()
        os.fsync(fh.fileno())


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def free_disk_bytes(path: str) -> int | None:
    try:
        usage = shutil.disk_usage(path)
        return int(usage.free)
    except OSError:
        return None


def human_bytes(n: float | None) -> str:
    if n is None:
        return "未知"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} TB"


# --------------------------------------------------------------------------- 命名
_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(text: str | None, *, max_len: int = 32, default: str = "x") -> str:
    """生成 Linux/Windows 都安全的名字片段（只保留 ASCII 字母数字 . _ -）。"""
    if not text:
        return default
    cleaned = _NAME_RE.sub("-", str(text)).strip("-._")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned:
        return default
    return cleaned[:max_len]


def new_token(n: int = 4) -> str:
    """短随机 token（十六进制），用于目录/请求 ID 去重。"""
    return os.urandom(max(1, (n + 1) // 2)).hex()[:n]


def _rand_token(n: int = 6) -> str:
    """原子写临时文件名用的短随机串。"""
    return os.urandom(max(1, (n + 1) // 2)).hex()[:n]


def unique_child(parent: str, stem: str, suffix: str = "") -> str:
    """在 parent 下找一个不存在的名字。调用方可通过 mkdir(exist_ok=False) 抢占。"""
    candidate = os.path.join(parent, stem + suffix)
    i = 2
    while os.path.exists(candidate):
        candidate = os.path.join(parent, f"{stem}-{i}{suffix}")
        i += 1
    return candidate


def rel_posix(path: str, root: str) -> str:
    """返回相对 root 的 POSIX 风格路径（元数据可跨平台阅读）。"""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return os.path.abspath(path).replace(os.sep, "/")
    return rel.replace(os.sep, "/")


def redact(text: str, secrets: Iterable[str | None]) -> str:
    """从日志/错误文本中移除相机密码等敏感串。"""
    out = str(text)
    for secret in secrets:
        if secret:
            out = out.replace(str(secret), "***")
    return out


# --------------------------------------------------------------------------- 版本信息
def _json_default(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if isinstance(obj, (bytes, bytearray)):
        return f"<{len(obj)} bytes>"
    return str(obj)


def package_versions() -> dict[str, Any]:
    """记录程序与依赖版本（session.json / keyframe meta 使用）。"""
    import platform

    info: dict[str, Any] = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "machine": platform.machine(),
    }
    try:
        import numpy

        info["numpy"] = numpy.__version__
    except Exception:  # noqa: BLE001
        info["numpy"] = None
    try:
        import PySide6

        info["pyside6"] = PySide6.__version__
    except Exception:  # noqa: BLE001
        info["pyside6"] = None
    return info


def ffmpeg_version(ffmpeg_path: str | None = None) -> str | None:
    """返回 ffmpeg 版本行（只取第一行），失败返回 None。"""
    global _FFMPEG_VERSION_CACHE
    if _FFMPEG_VERSION_CACHE is not None and not ffmpeg_path:
        return _FFMPEG_VERSION_CACHE
    exe = ffmpeg_path
    if exe is None:
        from at600p.video import find_ffmpeg

        try:
            exe = find_ffmpeg()
        except FileNotFoundError:
            return None
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=8)
        first = (out.stdout or out.stderr or "").splitlines()[0] if (out.stdout or out.stderr) else None
        if first and ffmpeg_path is None:
            _FFMPEG_VERSION_CACHE = first.strip()
        return first.strip() if first else None
    except Exception:  # noqa: BLE001
        return None


def set_ffmpeg_version_cache(version: str | None) -> None:
    """由真实后端在启动 ffmpeg 后写入实际版本，避免重复探测。"""
    global _FFMPEG_VERSION_CACHE
    _FFMPEG_VERSION_CACHE = version


def truncate_list(items: list[Any], maxlen: int) -> list[Any]:
    return items[-maxlen:] if maxlen > 0 else []
