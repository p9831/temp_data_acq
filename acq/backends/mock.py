"""模拟温度源帧、视频预览、相机配置及故障。"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import replace
from typing import Any, Callable

import numpy as np

from at600p.camera import PALETTES
from at600p.palette import get_palette

from ..config import CameraConnectionConfig
from ..models import (
    CalibrationSnapshot,
    CameraConfigSnapshot,
    CameraSettings,
    DeviceInfo,
    FocusState,
    TempFrame,
    VideoFrame,
    VideoHealth,
)
from ..protocol import (
    BackendError,
    CalibrationFailedError,
    ConnectionLostError,
)
from ..util import wall_iso

#: 合成温度场所用的固定线性标定（模拟值）
MOCK_CAL_A = 0.0095
MOCK_CAL_B = -20.0

class MockBackend:
    """实现 ``acq.protocol.CameraBackend`` 的模拟相机。"""

    name = "mock"
    is_mock = True

    def __init__(
        self,
        camera_config: CameraConnectionConfig | None = None,
        *,
        temp_fps: float = 15.0,
        video_fps: float = 12.0,
        seed: int = 0,
        width: int = 640,
        height: int = 512,
    ):
        self._cfg = camera_config or CameraConnectionConfig()
        self.temp_fps = max(0.5, float(temp_fps))
        self.video_fps = max(0.5, float(video_fps))
        self.width = int(width)
        self.height = int(height)
        self._rng = np.random.default_rng(int(seed))
        self._lock = threading.RLock()
        self._field: np.ndarray | None = None      # 最近一帧温度场（float32，只读）
        self._field_monotonic = 0.0
        self._x: np.ndarray | None = None
        self._y: np.ndarray | None = None
        self._sigma = max(8.0, 0.09 * self.width)
        self._iron_lut = np.asarray(get_palette("iron"), dtype=np.uint8)

        # 连接/取流
        self._connected = False
        self._streaming = False
        self._connection_lost = False
        self._stream_error: str | None = None
        self._stream_stop_at: float | None = None
        self._conn_seq = 0
        self._connection_id: str | None = None
        self._device: DeviceInfo | None = None
        self._temp_received = 0
        self._temp_seq = 0
        self._last_temp_mono = 0.0
        self._rtp_ts = 0
        self._next_temp_mono = 0.0

        # 视频
        self._video_received = 0
        self._video_seq = 0
        self._last_video_mono = 0.0
        self._latest_video: VideoFrame | None = None
        self._next_video_mono = 0.0

        # 配置/标定/对焦
        self._settings = CameraSettings()
        self._calibration: CalibrationSnapshot | None = None
        self._calib_version = 0
        self._focus_position = 580
        self._focus_journey = {"LowestPosition": 0, "HighestPosition": 1470}
        self._focus_locked = False
        self._locked_at_iso: str | None = None
        self._auto_focus_calls = 0
        self._focus_presets = {1: 420, 2: 580, 3: 740}

        # 故障注入
        self._faults: dict[str, Any] = {
            "calibration_fail": False,
            "drop_video_pairing": False,
            "stop_stream_after_s": None,
        }


    # ------------------------------------------------------------------ 属性
    @property
    def connection_id(self) -> str:
        with self._lock:
            return self._connection_id or ""

    @property
    def device(self) -> DeviceInfo | None:
        with self._lock:
            return self._device

    # ------------------------------------------------------------------ 生命周期
    def connect(self) -> DeviceInfo:
        with self._lock:
            if self._connected and self._device is not None:
                return self._device
            self._conn_seq += 1
            self._connection_id = f"conn_{self._conn_seq:04d}"
            self._device = DeviceInfo(
                host=self._cfg.host,
                serial="MOCK-0001",
                part_number="MOCK-AT600P",
                model="AT600P-mock",
                width=self.width,
                height=self.height,
                extra={"mock": True, "note": "模拟源：无真实设备，数值不代表实测"},
            )
            self._connected = True
            self._streaming = False
            self._connection_lost = False
            self._stream_error = None
            self._stream_stop_at = None
            self._calibration = None
            self._temp_seq = 0
            self._rtp_ts = 0
            self._video_seq = 0
            self._next_temp_mono = time.monotonic()
            self._next_video_mono = time.monotonic()
            return self._device

    def disconnect(self) -> None:
        with self._lock:
            self._streaming = False
            self._connected = False
            self._stream_stop_at = None

    def start_stream(self) -> None:
        with self._lock:
            if not self._connected:
                raise ConnectionLostError("模拟源未连接；请先 connect()")
            now = time.monotonic()
            self._streaming = True
            self._connection_lost = False
            self._stream_error = None
            self._next_temp_mono = now
            self._next_video_mono = now
            stop_after = self._faults.get("stop_stream_after_s")
            self._stream_stop_at = (now + float(stop_after)) if stop_after else None

    def stop_stream(self) -> None:
        with self._lock:
            self._streaming = False
            self._stream_stop_at = None

    def stream_health(self) -> dict[str, Any]:
        with self._lock:
            self._expire_stream_locked()
            age = (time.monotonic() - self._last_temp_mono) if self._last_temp_mono else None
            return {
                "connected": self._connected,
                "streaming": self._streaming,
                "error": self._stream_error,
                "frames_received": self._temp_received,
                "temp_fps": self.temp_fps if self._streaming else None,
                "last_frame_age_s": age,
                "connection_id": self._connection_id,
                "calibration_ok": self._calibration is not None,
                "mock": True,
            }

    # ------------------------------------------------------------------ 配置/标定
    def read_config(self) -> CameraConfigSnapshot:
        with self._lock:
            if not self._connected:
                raise BackendError("模拟源未连接，无法读取配置")
            settings = self._settings
            raw_readback = {
                "agc_mode": {"manual": 0, "auto0": 1, "auto1": 2}.get(settings.agc_mode, 0),
                "brightness": int(settings.brightness),
                "contrast": int(settings.contrast),
                "palette": int(settings.palette),
                "stretch_low_raw": int(round(settings.stretch_low_c * 10000)),
                "stretch_high_raw": int(round(settings.stretch_high_c * 10000)),
                "stretch_auto": bool(settings.stretch_auto),
                "emissivity": int(round(settings.emissivity * 10000)),
                "transmittance": int(round(settings.transmittance * 10000)),
                "reflected_temp": int(round(settings.reflected_temp_c * 10000)),
                "ambient_temp": int(round(settings.ambient_temp_c * 10000)),
                "distance": int(round(settings.distance_m * 10000)),
                "temperature_range": int(settings.temperature_range),
                "osd": {"FrameEnable": False, "AvgEnable": False},
                "focus": self._focus_raw_locked(),
            }
            return CameraConfigSnapshot(
                captured_at_monotonic=time.monotonic(),
                captured_at_wall_iso=wall_iso(),
                source="mock-device-readback",
                agc_mode=settings.agc_mode,
                brightness=int(settings.brightness),
                contrast=int(settings.contrast),
                palette=int(settings.palette),
                palette_name=PALETTES.get(int(settings.palette), f"未知({settings.palette})"),
                stretch_low_c=float(settings.stretch_low_c),
                stretch_high_c=float(settings.stretch_high_c),
                stretch_auto=bool(settings.stretch_auto),
                osd_enabled=False,
                emissivity=float(settings.emissivity),
                transmittance=float(settings.transmittance),
                reflected_temp_c=float(settings.reflected_temp_c),
                ambient_temp_c=float(settings.ambient_temp_c),
                distance_m=float(settings.distance_m),
                temperature_range=int(settings.temperature_range),
                focus=self._focus_state_locked(),
                lens_focal_length_mm=self._cfg.lens_focal_length_mm,
                fingerprint=self._fingerprint_locked(),
                raw_readback=raw_readback,
                warnings=["模拟源配置：数值由程序保存/读回，不是相机实测"],
                device=self._device,
            )

    def apply_config(self, settings: CameraSettings) -> CameraConfigSnapshot:
        problems = settings.validate()
        if problems:
            raise BackendError("相机配置非法: " + "; ".join(problems))
        if settings.osd_enabled:
            # 需求 §5：保存画面不得带测温数字/时间标题等烧录叠字
            raise BackendError("保存图不得开启 OSD")
        with self._lock:
            if not self._connected:
                raise BackendError("模拟源未连接，无法写入配置")
            self._settings = settings
            # 与真实相机的 configure_dataset 一致：测温参数变化使旧标定失效
            self._calibration = None
            return self.read_config()

    def calibrate(self) -> CalibrationSnapshot:
        with self._lock:
            self._require_stream_locked()
            if self._faults["calibration_fail"]:
                raise CalibrationFailedError("模拟源：标定故障注入（calibration_fail=True）")
            self._calib_version += 1
            ts = time.time()
            snapshot = CalibrationSnapshot(
                a=MOCK_CAL_A,
                b=MOCK_CAL_B,
                version=self._calib_version,
                timestamp=ts,
                timestamp_iso=wall_iso(ts),
                residual_mae=0.12,
                residual_max=0.41,
                n_points=16,
                ad_span=1180.0,
                temp_span=11.2,
                fingerprint=self._fingerprint_locked(),
                validation={
                    "ok": True,
                    "n": 16,
                    "mae": 0.18,
                    "max": 0.45,
                    "bias": 0.01,
                    "source": "mock-fixed-coefficients",
                    "note": "模拟源固定数值，不是真实相机校验结果",
                },
                quality_reasons=["模拟源：a/b 为固定值，仅用于流程验证，不代表实机标定质量"],
            )
            self._calibration = snapshot
            return snapshot

    def validate(self) -> dict[str, Any]:
        with self._lock:
            if self._faults["calibration_fail"]:
                raise CalibrationFailedError("模拟源：标定故障注入，无法校验")
            if self._calibration is None:
                raise CalibrationFailedError("尚未标定，无法校验")
            return {
                "ok": True,
                "n": 16,
                "mae": 0.18,
                "max": 0.45,
                "bias": 0.01,
                "source": "mock",
                "note": "模拟源固定数值，不是真实相机校验结果",
            }

    # ------------------------------------------------------------------ 对焦
    def auto_focus(self, lenstype: int | None = None) -> FocusState:
        with self._lock:
            self._require_connected_locked()
            # 模拟源没有真实光学系统：把焦点放到预置的正常位置并锁定。
            self._auto_focus_calls += 1
            self._focus_position = int(self._focus_presets[2])
            self._focus_locked = True
            self._locked_at_iso = wall_iso()
            return self._focus_state_locked()

    def lock_focus(self) -> FocusState:
        with self._lock:
            self._require_connected_locked()
            self._focus_locked = True
            self._locked_at_iso = wall_iso()
            return self._focus_state_locked()

    def get_focus(self) -> FocusState:
        with self._lock:
            self._require_connected_locked()
            return self._focus_state_locked()

    def nudge_focus(self, shottype: int = 1, adjusttype: int = 1) -> FocusState:
        with self._lock:
            self._require_connected_locked()
            direction = 1 if int(shottype) == 1 else -1
            step = 20 if int(adjusttype) == 0 else 4
            self._focus_position = int(
                max(self._focus_journey["LowestPosition"],
                    min(self._focus_journey["HighestPosition"],
                        self._focus_position + direction * step))
            )
            return self._focus_state_locked()

    def focus_preset(self, num: int) -> FocusState:
        with self._lock:
            self._require_connected_locked()
            if int(num) not in self._focus_presets:
                raise BackendError(f"模拟源没有预置位 {num}（可用 1/2/3）")
            self._focus_position = self._focus_presets[int(num)]
            self._focus_locked = False
            return self._focus_state_locked()

    # ------------------------------------------------------------------ 温度帧
    def read_temp_frame(self, timeout: float = 2.0) -> TempFrame | None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                self._require_stream_locked()
                if self._faults["calibration_fail"]:
                    raise CalibrationFailedError("模拟源：标定故障注入，不能输出温度")
                if self._calibration is None:
                    # 与真机一致：标定失效（配置变化/重连）后必须显式重新 calibrate()
                    raise CalibrationFailedError("模拟源尚未标定；请先 calibrate()")
                now = time.monotonic()
                due = self._next_temp_mono
                if now >= due:
                    frame = self._make_temp_frame_locked(now)
                    interval = 1.0 / self.temp_fps
                    nxt = due + interval
                    if nxt < now - interval:   # 落后太多：不补帧，从现在重新计时
                        nxt = now
                    self._next_temp_mono = nxt
                    return frame
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.01, remaining))

    def _make_temp_frame_locked(self, now: float) -> TempFrame:
        field = self._ensure_field_locked(now)
        ad = np.clip(np.rint((field - MOCK_CAL_B) / MOCK_CAL_A), 0, 65535).astype(np.uint16)
        ad.setflags(write=False)
        self._temp_seq += 1
        self._temp_received += 1
        self._last_temp_mono = now
        self._rtp_ts = (self._rtp_ts + int(round(90000.0 / self.temp_fps))) & 0xFFFFFFFF
        wall = time.time()
        return TempFrame(
            ad=ad,
            width=self.width,
            height=self.height,
            rtp_ts=self._rtp_ts,
            recv_monotonic=now,
            recv_wall=wall,
            recv_wall_iso=wall_iso(wall),
            frame_seq=self._temp_seq,
            connection_id=self._connection_id or "",
            calibration=self._calibration,
            source="mock-synthetic-field",
            warnings=("模拟源：合成温度场，非真实测量",),
        )

    def _ensure_field_locked(self, now: float) -> np.ndarray:
        if self._x is None:
            yy, xx = np.mgrid[0:self.height, 0:self.width]
            self._x = xx.astype(np.float32)
            self._y = yy.astype(np.float32)
        period = 8.0
        cx = self.width * 0.5 + self.width * 0.18 * math.sin(2.0 * math.pi * now / period)
        cy = self.height * 0.45 + self.height * 0.09 * math.cos(
            2.0 * math.pi * now / (period * 1.37)
        )
        dx = self._x - np.float32(cx)
        dy = self._y - np.float32(cy)
        sigma2 = np.float32(2.0 * self._sigma * self._sigma)
        blob = np.exp(-(dx * dx + dy * dy) / sigma2)
        field = (np.float32(23.6) + np.float32(0.8) * (self._x / np.float32(self.width))
                 + np.float32(11.0) * blob)
        field = np.asarray(field, dtype=np.float32)
        field.setflags(write=False)
        self._field = field
        self._field_monotonic = now
        return field

    # ------------------------------------------------------------------ 视频帧
    def get_video_frame(self, timeout: float = 0.5) -> VideoFrame | None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                self._require_stream_soft_locked()
                if not self._streaming or self._connection_lost:
                    return None
                now = time.monotonic()
                frame = self._latest_video
                if frame is not None and now - frame.recv_monotonic <= self._cfg.max_video_age_s:
                    if now < self._next_video_mono:
                        return frame
                if now >= self._next_video_mono:
                    frame = self._make_video_frame_locked(now)
                    self._next_video_mono = max(
                        self._next_video_mono + 1.0 / self.video_fps, now
                    )
                    return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.003)

    def get_video_frame_after(self, monotonic_ts: float,
                              timeout: float = 2.0) -> VideoFrame | None:
        if self._faults["drop_video_pairing"]:
            return None
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                self._require_stream_soft_locked()
                if not self._streaming or self._connection_lost:
                    return None
                now = time.monotonic()
                frame = self._latest_video
                if (frame is not None and frame.recv_monotonic >= monotonic_ts
                        and now - frame.recv_monotonic <= self._cfg.max_video_age_s):
                    return frame
                if now >= self._next_video_mono:
                    frame = self._make_video_frame_locked(now)
                    self._next_video_mono = max(
                        self._next_video_mono + 1.0 / self.video_fps, now
                    )
                    if frame.recv_monotonic >= monotonic_ts:
                        return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.003)

    def _make_video_frame_locked(self, now: float) -> VideoFrame:
        field = self._ensure_field_locked(now)
        low, high = self._stretch_range_locked(field)
        rgb = self._render_rgb_locked(field, low, high)
        self._video_seq += 1
        self._video_received += 1
        self._last_video_mono = now
        wall = time.time()
        frame = VideoFrame(
            rgb=rgb,
            width=self.width,
            height=self.height,
            recv_monotonic=now,
            recv_wall=wall,
            recv_wall_iso=wall_iso(wall),
            seq=self._video_seq,
            connection_id=self._connection_id or "",
            # 模拟视频由温度场自渲染，诚实标为 render 而不是"相机原生画面"
            image_source="render",
        )
        self._latest_video = frame
        return frame

    def _stretch_range_locked(self, field: np.ndarray) -> tuple[float, float]:
        settings = self._settings
        if settings.stretch_auto:
            return float(np.min(field)), float(np.max(field))
        low = float(settings.stretch_low_c)
        high = float(settings.stretch_high_c)
        if high <= low:
            high = low + 1.0
        return low, high

    def _render_rgb_locked(self, field: np.ndarray, low: float, high: float) -> bytes:
        span = float(high) - float(low)
        if span <= 0:
            span = 1.0
        idx = ((field - np.float32(low)) * np.float32(255.0 / span)).astype(np.int32)
        np.clip(idx, 0, 255, out=idx)
        rgb = self._iron_lut[idx].tobytes()
        return rgb

    def video_health(self) -> VideoHealth:
        with self._lock:
            self._expire_stream_locked()
            running = bool(self._streaming and not self._connection_lost)
            error = self._stream_error if not running else None
            return VideoHealth(
                running=running,
                error=error,
                latest_monotonic=self._last_video_mono,
                fps=self.video_fps if running else None,
                width=self.width,
                height=self.height,
                frames_received=self._video_received,
            )

    # ------------------------------------------------------------------ 故障注入
    def set_faults(
        self,
        *,
        calibration_fail: bool = False,
        drop_video_pairing: bool = False,
        stop_stream_after_s: float | None = None,
    ) -> None:
        """设置故障注入开关（每次调用整体替换；None 表示关闭）。"""
        with self._lock:
            self._faults["calibration_fail"] = bool(calibration_fail)
            self._faults["drop_video_pairing"] = bool(drop_video_pairing)
            self._faults["stop_stream_after_s"] = stop_stream_after_s
            if calibration_fail:
                # 标定失效：与真实相机配置变化后的行为一致，不能继续输出"看似正常"的温度
                self._calibration = None
            if stop_stream_after_s is not None and self._streaming:
                self._stream_stop_at = time.monotonic() + float(stop_stream_after_s)

    def simulate_connection_loss(self) -> None:
        """模拟断流：连接实例失效，之后 read_temp_frame 抛 ConnectionLostError。

        恢复流程与真机一致：重新 ``connect()``（生成新的 connection_id）→
        ``start_stream()`` → 重新标定，之后才继续输出温度。
        """
        with self._lock:
            self._connected = False
            self._connection_lost = True
            self._streaming = False
            self._calibration = None
            self._stream_error = "模拟源：连接丢失（测试注入）"

    # ------------------------------------------------------------------ 内部工具
    def _require_connected_locked(self) -> None:
        if not self._connected:
            raise BackendError("模拟源未连接；请先 connect()")

    def _expire_stream_locked(self) -> None:
        if self._stream_stop_at is not None and not self._connection_lost:
            if time.monotonic() >= self._stream_stop_at:
                self._connection_lost = True
                self._streaming = False
                self._stream_error = "模拟源：取流已停止（stop_stream_after_s 故障注入）"

    def _require_stream_locked(self) -> None:
        if not self._connected:
            raise ConnectionLostError(self._stream_error or "模拟源未连接或连接已丢失")
        self._expire_stream_locked()
        if self._connection_lost:
            raise ConnectionLostError(self._stream_error or "模拟源：连接已断开")
        if not self._streaming:
            raise ConnectionLostError("模拟源：取流未启动；请先 start_stream()")

    def _require_stream_soft_locked(self) -> None:
        """只做超时断流判定，不抛异常（视频接口按协议返回 None）。"""
        self._expire_stream_locked()

    def _fingerprint_locked(self) -> dict[str, Any]:
        s = self._settings
        return {
            "temperature_range": int(s.temperature_range),
            "emissivity": int(round(s.emissivity * 10000)),
            "distance": int(round(s.distance_m * 10000)),
            "reflected_temp": int(round(s.reflected_temp_c * 10000)),
            "ambient_temp": int(round(s.ambient_temp_c * 10000)),
            "transmittance": int(round(s.transmittance * 10000)),
        }

    def _focus_raw_locked(self) -> dict[str, Any]:
        return {"position": int(self._focus_position),
                "journey": dict(self._focus_journey)}

    def _focus_state_locked(self) -> FocusState:
        note = FocusState().note
        if self._cfg.focus_note:
            note = note + "；现场备注：" + str(self._cfg.focus_note)
        return FocusState(
            motor_position=int(self._focus_position),
            journey=dict(self._focus_journey),
            locked=bool(self._focus_locked),
            locked_at_iso=self._locked_at_iso,
            auto_focus_calls=self._auto_focus_calls,
            note=note,
        )


__all__ = ["MockBackend", "MOCK_CAL_A", "MOCK_CAL_B"]
