"""相机温度帧的单一读取入口与滚动缓存。

需求 3/6/7 的核心约束：

- **只允许一个线程读 SDK 温度流**，其它消费者（定时采样、手动补存、界面状态）
  都从这里拿已缓存的不可变帧，避免多消费者互相抢帧；
- 保留数秒滚动缓存，手动补存点下时立即固定当时的最新新鲜帧引用；
- 检测标定版本变化（自动/手动重新标定）并通知上层持久化新版本；
- 检测连接实例变化、断流和错误，供界面显示「画面过期/不可用」。

本模块不依赖 Qt，可在无界面 E2E 自检中使用。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

from .models import CalibrationSnapshot, TempFrame
from .protocol import CameraBackend, ConnectionLostError


class CameraHub:
    """后台持续读取温度帧，维护有界滚动缓存与健康状态。"""

    def __init__(
        self,
        backend: CameraBackend,
        rolling_seconds: float = 3.0,
        max_frames: int = 600,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.backend = backend
        self.rolling_seconds = max(1.0, float(rolling_seconds))
        self.max_frames = max(8, int(max_frames))
        self._clock = clock
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._frames: deque[TempFrame] = deque(maxlen=self.max_frames)
        self._latest: TempFrame | None = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reading_paused = False
        self._in_read = False

        self._error: str | None = None
        self._error_active = False
        self._received = 0
        self._read_errors = 0
        self._last_frame_monotonic = 0.0
        self._last_frame_wall_iso = ""
        self._fps_marks: deque[float] = deque(maxlen=256)
        self._fps: float | None = None
        self._connection_id: str | None = None
        self._calibration_version: int | None = None

        self._calibration_listeners: list[Callable[[CalibrationSnapshot], None]] = []
        self._error_listeners: list[Callable[[str | None], None]] = []
        self._connection_listeners: list[Callable[[str], None]] = []
        self._frame_listeners: list[Callable[[TempFrame], None]] = []

    # ------------------------------------------------------------ 生命周期
    def start(self) -> "CameraHub":
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("CameraHub 已在运行")
        self._stop.clear()
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="camera-hub", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> bool:
        self._running = False
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        clean = thread is None or not thread.is_alive()
        if clean:
            self._thread = None
        with self._cond:
            self._cond.notify_all()
        return clean

    @property
    def running(self) -> bool:
        return bool(self._running and self._thread is not None and self._thread.is_alive())

    # ------------------------------------------------------------ 回调
    def add_calibration_listener(self, cb: Callable[[CalibrationSnapshot], None]) -> None:
        self._calibration_listeners.append(cb)

    def add_error_listener(self, cb: Callable[[str | None], None]) -> None:
        self._error_listeners.append(cb)

    def add_connection_listener(self, cb: Callable[[str], None]) -> None:
        self._connection_listeners.append(cb)

    def add_frame_listener(self, cb: Callable[[TempFrame], None]) -> None:
        self._frame_listeners.append(cb)

    # ------------------------------------------------------------ 读取线程
    def _loop(self) -> None:
        while self._running:
            with self._cond:
                while self._reading_paused and not self._stop.is_set():
                    self._cond.wait(0.1)
                if self._stop.is_set():
                    break
                self._in_read = True
            try:
                frame = self.backend.read_temp_frame(timeout=0.25)
            except ConnectionLostError as exc:
                self._set_error(f"温度数据流中断: {exc}")
                self._sleep(0.3)
                continue
            except Exception as exc:  # noqa: BLE001
                self._read_errors += 1
                self._set_error(f"读取温度帧失败: {exc}")
                self._sleep(0.2)
                continue
            finally:
                with self._cond:
                    self._in_read = False
                    self._cond.notify_all()
            if frame is None:
                continue
            self._ingest(frame)

    def _sleep(self, seconds: float) -> None:
        # 用 stop event 等待，close 时能快速退出
        self._stop.wait(seconds)

    def _ingest(self, frame: TempFrame) -> None:
        now = self._clock()
        calibration_changed: CalibrationSnapshot | None = None
        connection_changed: str | None = None
        with self._cond:
            self._frames.append(frame)
            self._latest = frame
            self._received += 1
            self._last_frame_monotonic = frame.recv_monotonic
            self._last_frame_wall_iso = frame.recv_wall_iso
            self._fps_marks.append(frame.recv_monotonic)
            while self._fps_marks and now - self._fps_marks[0] > 3.0:
                self._fps_marks.popleft()
            if len(self._fps_marks) >= 2:
                span = self._fps_marks[-1] - self._fps_marks[0]
                if span > 0:
                    self._fps = round((len(self._fps_marks) - 1) / span, 2)
            if self._calibration_version != frame.calibration.version:
                self._calibration_version = frame.calibration.version
                calibration_changed = frame.calibration
            if self._connection_id != frame.connection_id:
                self._connection_id = frame.connection_id
                connection_changed = frame.connection_id
            if self._error_active:
                self._error = None
                self._error_active = False
                clear_error = True
            else:
                clear_error = False
            self._trim_locked(now)
            self._cond.notify_all()

        if clear_error:
            self._notify_error(None)
        if connection_changed is not None:
            for cb in list(self._connection_listeners):
                self._safe(cb, connection_changed)
        if calibration_changed is not None:
            for cb in list(self._calibration_listeners):
                self._safe(cb, calibration_changed)
        for cb in list(self._frame_listeners):
            self._safe(cb, frame)

    def _trim_locked(self, now: float) -> None:
        cutoff = now - self.rolling_seconds
        while len(self._frames) > 1 and self._frames[0].recv_monotonic < cutoff:
            self._frames.popleft()

    def _set_error(self, message: str) -> None:
        with self._cond:
            self._error = message
            already = self._error_active
            self._error_active = True
            self._cond.notify_all()
        if not already:
            self._notify_error(message)

    def _notify_error(self, message: str | None) -> None:
        for cb in list(self._error_listeners):
            self._safe(cb, message)

    @staticmethod
    def _safe(cb: Callable[..., Any], arg: Any) -> None:
        try:
            cb(arg)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 读取缓存
    def latest_temp(self, max_age_s: float | None = None,
                    now: float | None = None) -> TempFrame | None:
        """最新一帧；给定 max_age_s 时超过新鲜度门槛返回 None。"""
        now = self._clock() if now is None else now
        with self._lock:
            frame = self._latest
        if frame is None:
            return None
        if max_age_s is not None and (now - frame.recv_monotonic) > max_age_s:
            return None
        return frame

    def newest_temp(self) -> TempFrame | None:
        with self._lock:
            return self._latest

    def frames_snapshot(self) -> list[TempFrame]:
        with self._lock:
            return list(self._frames)

    def find_temp_near(self, monotonic_ts: float, max_age_s: float | None = None) -> TempFrame | None:
        """在滚动缓存中找接收时间最接近给定时刻的帧（排序/补偿用）。"""
        with self._lock:
            frames = list(self._frames)
        if not frames:
            return None
        best = min(frames, key=lambda f: abs(f.recv_monotonic - monotonic_ts))
        if max_age_s is not None and abs(best.recv_monotonic - monotonic_ts) > max_age_s:
            return None
        return best

    def wait_for_frame_after(self, monotonic_ts: float, timeout: float = 2.0) -> TempFrame | None:
        deadline = self._clock() + timeout
        with self._cond:
            while True:
                for frame in reversed(self._frames):
                    if frame.recv_monotonic >= monotonic_ts:
                        return frame
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.2))

    # ------------------------------------------------------------ 暂停读取（标定/校验时避免与读线程抢帧）
    def pause_reading(self, timeout: float = 3.0) -> bool:
        """暂停 hub 的读线程，并等待当前 read 调用返回。返回是否已暂停。"""
        deadline = self._clock() + max(0.0, timeout)
        with self._cond:
            self._reading_paused = True
            while self._in_read:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return False
                self._cond.wait(min(remaining, 0.05))
        return True

    def resume_reading(self) -> None:
        with self._cond:
            self._reading_paused = False
            self._cond.notify_all()

    def clear(self) -> None:
        with self._cond:
            self._frames.clear()
            self._latest = None
            self._cond.notify_all()

    # ------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            latest = self._latest
            return {
                "running": self.running,
                "error": self._error,
                "received": self._received,
                "read_errors": self._read_errors,
                "buffered": len(self._frames),
                "temp_fps": self._fps,
                "last_frame_age_s": (now - latest.recv_monotonic) if latest else None,
                "last_frame_monotonic": self._last_frame_monotonic,
                "last_frame_wall_iso": self._last_frame_wall_iso,
                "connection_id": self._connection_id,
                "calibration_version": self._calibration_version,
                "rolling_seconds": self.rolling_seconds,
            }
