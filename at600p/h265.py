"""H265 RTP 解包 + ffmpeg 解码（与测温数据共用同一条 RTSP 连接）。

相机视频轨是 H265（RTP PT=98），payload 为 12 字节 RTP 头 + RFC7798 负载
（单 NAL / FU 分片 / AP 聚合）。这里把 H265 基本流（Annex-B）喂给 ffmpeg，
由 ffmpeg 负责解码，输出 rgb24 帧。

可靠性约定同 video.py：延迟加载 ffmpeg、stderr 独立消费、断流后不返回旧帧、
start()/stop() 清理缓存、stop() 先杀掉子进程再关管道避免死锁。
"""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from collections import deque

WIDTH = 640
HEIGHT = 512
FRAME_BYTES = WIDTH * HEIGHT * 3
DEFAULT_MAX_AGE = 1.0

START_CODE = b"\x00\x00\x00\x01"


def rtp_to_annexb(payload: bytes) -> list[bytes]:
    """把一包视频 RTP 负载（不含 12 字节 RTP 头）转成 Annex-B 片段列表。"""
    if len(payload) < 2:
        return []
    hdr0, hdr1 = payload[0], payload[1]
    nal_type = (hdr0 >> 1) & 0x3F
    if nal_type < 48:  # 单 NAL
        return [START_CODE + payload]
    if nal_type == 49:  # FU
        if len(payload) < 3:
            return []
        fu = payload[2]
        start = bool(fu & 0x80)
        fu_type = fu & 0x3F
        if start:
            hdr = bytes([(hdr0 & 0x81) | (fu_type << 1), hdr1])
            return [START_CODE + hdr + payload[3:]]
        # 中间/结束分片：直接续写数据，不能再加起始码
        return [payload[3:]] if len(payload) > 3 else []
    if nal_type == 48:  # AP 聚合包
        out = []
        i = 2
        while i + 2 <= len(payload):
            size = int.from_bytes(payload[i:i + 2], "big")
            i += 2
            nal = payload[i:i + size]
            i += size
            if nal:
                out.append(START_CODE + nal)
        return out
    return []


class H265Decoder:
    """把 Annex-B NAL 喂给 ffmpeg，后台线程缓存最新 RGB 帧。"""

    def __init__(self, ffmpeg: str | None = None, max_age: float = DEFAULT_MAX_AGE):
        self.ffmpeg_path = ffmpeg
        self.max_age = max_age
        self.proc: subprocess.Popen | None = None
        self.latest: bytes | None = None
        self.latest_ts: float = 0.0
        self.latest_seq: int = 0
        self.latest_record: tuple[bytes, float, int] | None = None
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue(maxsize=2000)
        self._running = False
        self._threads: list[threading.Thread] = []
        self.error: str | None = None
        self.stderr_log: deque[str] = deque(maxlen=50)

    def start(self) -> None:
        if self._running:
            raise RuntimeError("H265 解码器已在运行")
        from .video import find_ffmpeg

        ffmpeg = find_ffmpeg(self.ffmpeg_path)
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            # 实机（AT600P + ffmpeg 6.1）验证：nobuffer/probesize=32/analyzeduration=0
            # 会破坏 H.265 解析（PPS id out of range / Could not find ref with POC），
            # 只保留 low_delay 即可实时解码。
            "-flags", "low_delay",
            "-f", "hevc", "-i", "pipe:0",
            "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE,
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
        self._threads = [
            threading.Thread(target=self._writer, name="h265-in", daemon=True),
            threading.Thread(target=self._reader, name="h265-out", daemon=True),
            threading.Thread(target=self._drain_stderr, name="h265-err", daemon=True),
        ]
        for t in self._threads:
            t.start()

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

    def feed(self, payload: bytes) -> None:
        """喂入一包视频 RTP 负载（不含 RTP 头）。"""
        for nal in rtp_to_annexb(payload):
            try:
                self._q.put_nowait(nal)
            except queue.Full:
                pass

    def _writer(self) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            return
        stdin = proc.stdin
        while self._running:
            try:
                nal = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                stdin.write(nal)
                stdin.flush()
            except Exception:  # noqa: BLE001
                break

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
            with self._lock:
                self.error = " ".join(list(self.stderr_log)[-3:]) or "ffmpeg 视频流结束"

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

    def get_latest_record(self, timeout: float = 2.0,
                          max_age: float | None = None) -> tuple[bytes, float, int] | None:
        max_age = self.max_age if max_age is None else max_age
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if self.latest_record is not None and self._running and self.error is None:
                    data, ts, seq = self.latest_record
                    if time.monotonic() - ts <= max_age:
                        return data, ts, seq
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)

    def get_latest(self, timeout: float = 2.0, max_age: float | None = None) -> bytes | None:
        rec = self.get_latest_record(timeout, max_age)
        return rec[0] if rec is not None else None

    def get_frame_after_record(self, monotonic_ts: float,
                               timeout: float = 2.0) -> tuple[bytes, float, int] | None:
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if self.latest_record is not None and self._running and self.error is None:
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
        # 先终止/杀掉子进程，解除可能卡住的 write/read，再清理管道
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:  # noqa: BLE001
                    pass
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads = []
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
