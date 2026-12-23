"""通过 ffmpeg 解码相机 H265 视频流，保存相机渲染的干净伪彩帧。

可靠性约定：
- ffmpeg 延迟到 start() 才查找/启动（video_mode="none" 不需要 ffmpeg）；
- stderr 由独立线程持续消费，避免管道写满卡死解码；
- 视频帧带接收单调时钟；get_latest() 只在“运行中 + 未报错 + 帧足够新”时返回，
  断流后不会把最后一张旧图当新图返回；
- start()/stop() 会清理缓存。
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from collections import deque

WIDTH = 640
HEIGHT = 512
FRAME_BYTES = WIDTH * HEIGHT * 3
DEFAULT_MAX_AGE = 1.0


def find_ffmpeg(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for name in ("ffmpeg", "ffmpeg.exe"):
        path = shutil.which(name)
        if path:
            return path
    raise FileNotFoundError("找不到 ffmpeg，请安装或在参数中指定路径")


class VideoGrabber:
    """后台用 ffmpeg 解码 RTSP 视频，缓存最新一帧 RGB24。"""

    def __init__(self, rtsp_url: str, ffmpeg: str | None = None, fps: int = 25,
                 max_age: float = DEFAULT_MAX_AGE):
        self.rtsp_url = rtsp_url
        self.ffmpeg_path = ffmpeg
        self.fps = fps
        self.max_age = max_age
        self.proc: subprocess.Popen | None = None
        self.latest: bytes | None = None
        self.latest_ts: float = 0.0
        self.latest_seq: int = 0
        self.latest_record: tuple[bytes, float, int] | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._running = False
        self.error: str | None = None
        self.stderr_log: deque[str] = deque(maxlen=50)

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._running:
            raise RuntimeError("视频解码器已在运行")
        ffmpeg = find_ffmpeg(self.ffmpeg_path)  # 只有真正要用视频时才查
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp", "-i", self.rtsp_url,
            "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with self._lock:
            self.latest = None
            self.latest_ts = 0.0
            self.latest_record = None
            self.latest_seq = 0
            self.latest_record = None
            self.error = None
            self.stderr_log.clear()
        self._running = True
        self._thread = threading.Thread(target=self._reader, name="video-rx", daemon=True)
        self._stderr_thread = threading.Thread(target=self._drain_stderr, name="video-err", daemon=True)
        self._thread.start()
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in iter(proc.stderr.readline, b""):
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self.stderr_log.append(text)
        except Exception:  # noqa: BLE001
            pass

    def _reader(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        out = proc.stdout
        while self._running:
            data = out.read(FRAME_BYTES)
            if not data or len(data) < FRAME_BYTES:
                break
            with self._lock:
                ts = time.monotonic()
                self.latest_seq += 1
                self.latest = data
                self.latest_ts = ts
                self.latest_record = (data, ts, self.latest_seq)
        if self._running:
            self._running = False
            err = " ".join(list(self.stderr_log)[-3:]) or "ffmpeg 视频流结束"
            with self._lock:
                self.error = err

    @property
    def running(self) -> bool:
        return self._running

    def health(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "error": self.error,
                "latest_ts": self.latest_ts,
                "age": (time.monotonic() - self.latest_ts) if self.latest_ts else None,
            }

    # ------------------------------------------------------------ 取帧
    def get_latest_record(self, timeout: float = 2.0,
                          max_age: float | None = None) -> tuple[bytes, float, int] | None:
        """返回足够新的最新帧记录 (data, recv_ts, seq)，同一把锁内取得。"""
        max_age = self.max_age if max_age is None else max_age
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if (self.latest_record is not None and self._running and self.error is None):
                    data, ts, seq = self.latest_record
                    if time.monotonic() - ts <= max_age:
                        return data, ts, seq
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.02)

    def get_latest(self, timeout: float = 2.0, max_age: float | None = None) -> bytes | None:
        rec = self.get_latest_record(timeout, max_age)
        return rec[0] if rec is not None else None

    def get_frame_after_record(self, monotonic_ts: float,
                               timeout: float = 2.0) -> tuple[bytes, float, int] | None:
        """等待一帧在 monotonic_ts 之后接收到的视频帧记录。"""
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if (self.latest_record is not None and self._running and self.error is None):
                    data, ts, seq = self.latest_record
                    if ts >= monotonic_ts:
                        return data, ts, seq
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)

    def get_frame_after(self, monotonic_ts: float, timeout: float = 2.0) -> bytes | None:
        rec = self.get_frame_after_record(monotonic_ts, timeout)
        return rec[0] if rec is not None else None

    def stop(self) -> None:
        self._running = False
        proc = self.proc
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        for t in (self._thread, self._stderr_thread):
            if t is not None:
                t.join(timeout=1.0)
        self._thread = self._stderr_thread = None
        self.proc = None
        with self._lock:
            self.latest = None
            self.latest_ts = 0.0
            self.latest_record = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()


def grab_one(rtsp_url: str, ffmpeg: str | None = None, timeout: float = 15.0) -> bytes:
    """单次抓一帧 RGB24（独立连接，适合偶尔取图）。"""
    ff = find_ffmpeg(ffmpeg)
    cmd = [
        ff, "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
        "-i", rtsp_url, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True).stdout
    if len(out) < FRAME_BYTES:
        raise RuntimeError(f"ffmpeg 只返回了 {len(out)} 字节")
    return out[:FRAME_BYTES]
