from __future__ import annotations

import os
import shutil
from urllib.parse import urlsplit


def resolve_ffmpeg(explicit: str | None = None) -> str:
    """定位 ffmpeg：显式配置 → PATH → 测试环境变量。

    生产环境使用系统/配置的 ffmpeg；``ACQ_TEST_FFMPEG`` 仅用于测试环境显式指定。
    """
    if explicit:
        text = str(explicit)
        if os.path.isfile(text):
            return text
        found = shutil.which(text)
        if found:
            return found
        raise FileNotFoundError(f"指定的 ffmpeg 不存在: {text}")
    # 测试环境可用 ACQ_TEST_FFMPEG 显式指定；生产环境直接用系统 ffmpeg。
    env = os.environ.get("ACQ_TEST_FFMPEG")
    if env and os.path.isfile(env):
        return env
    for name in ("ffmpeg", "ffmpeg.exe"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError(
        "找不到 ffmpeg：请在配置中设置 camera.ffmpeg_path，或把 ffmpeg 加入 PATH"
    )


def url_password(url: str | None) -> str:
    """从 RTSP URL 中取密码（只用于脱敏，不保存 URL 明文）。"""
    if not url:
        return ""
    try:
        return urlsplit(url).password or ""
    except ValueError:
        return ""
