"""AT600P 取流、预览、配置和温度标定。"""

from __future__ import annotations

import threading
from dataclasses import replace
import time
from collections import deque
from typing import Any

import numpy as np

from at600p.camera import PALETTES, CameraError
from at600p.live import CalibrationError, FrameError
from at600p.rtsp import RTSPError
from at600p.sdk import AT600P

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
from ..ffmpeg import resolve_ffmpeg, url_password
from ..util import redact, wall_iso

#: 对焦能力的固定 caveat（需求 §5：停止电机 ≠ 永久禁用自动对焦）
FOCUS_CAVEAT = (
    "lock_focus() 只调用 StopFocusMotorRotate 并读回位置；"
    "停止电机不自动等于永久禁用所有自动对焦行为，需实机观察确认。"
)


class RealBackend:
    """AT600P 真实相机后端。"""

    name = "at600p-real"
    is_mock = False

    def __init__(self, camera_config: CameraConnectionConfig):
        if camera_config is None:
            raise ValueError("RealBackend 需要 CameraConnectionConfig")
        self._cfg = camera_config
        self._lock = threading.RLock()
        self._cam: AT600P | None = None
        self._device: DeviceInfo | None = None
        self._connection_id: str | None = None
        self._conn_seq = 0
        self._streaming = False
        self._stream_error: str | None = None
        # HTTP 登录密码与自定义 RTSP URL 里的密码都要脱敏；SDK 的部分异常会带完整 URL。
        self._secrets = [s for s in (
            str(camera_config.password) if camera_config.password else "",
            url_password(camera_config.rtsp_url),
        ) if s]
        self._calibrations: dict[int, CalibrationSnapshot] = {}
        self._calibration_version_offset = 0
        self._last_calibration_version = 0
        self._last_fingerprint: dict[str, Any] | None = None
        self._focus_locked = False
        self._locked_at_iso: str | None = None
        self._focus_position: int | None = None
        self._focus_journey: dict[str, Any] | None = None
        self._auto_focus_calls = 0
        self._focus_read_error: str | None = None
        self._fps_mode = "tap" if camera_config.video_connection == "tap" else "rtsp"

        self._decoder = None

        self._video_marks: deque[tuple[float, int]] = deque(maxlen=128)
        self._video_frames = 0
        self._video_seq = 0
        self._last_video: VideoFrame | None = None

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
            if self._cam is not None:
                return self._device
            mode = "pipe" if self._fps_mode == "tap" else "rtsp"
            cam = AT600P(
                host=self._cfg.host,
                user=self._cfg.user,
                password=self._cfg.password,
                rtsp_url=self._cfg.rtsp_url,
                ffmpeg=resolve_ffmpeg(self._cfg.ffmpeg_path),
                recalibrate_interval=float(self._cfg.auto_recalibrate_interval_s),
                video_mode=mode,
                max_pair_delta=float(self._cfg.max_pair_delta_s),
                pair_timeout=float(self._cfg.pair_timeout_s),
                max_video_age=float(self._cfg.max_video_age_s),
            )
            try:
                cam.connect()
            except Exception as exc:  # noqa: BLE001 - 统一转后端异常并脱敏
                raise self._map_error(exc, "连接相机失败") from exc
            self._cam = cam
            self._conn_seq += 1
            self._connection_id = f"conn_{self._conn_seq:04d}"
            self._device = self._device_from_raw(getattr(cam, "device", {}) or {})
            self._streaming = False
            self._stream_error = None
            self._calibration_version_offset = self._last_calibration_version
            self._calibrations = {}
            self._last_fingerprint = None
            self._focus_locked = False
            self._locked_at_iso = None
            self._focus_position = None
            self._focus_journey = None
            self._focus_read_error = None
            self._reset_video_stats_locked()
            if self._cfg.lock_focus_on_connect:
                try:
                    self._update_focus_from_raw(cam.lock_focus(), locked=True)
                except Exception as exc:  # noqa: BLE001 - 锁定对焦失败不影响连接
                    self._focus_read_error = self._redact(f"连接时停止对焦电机失败: {exc}")
            return self._device

    def disconnect(self) -> None:
        try:
            self.stop_stream()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            cam = self._cam
            self._cam = None
            self._streaming = False
        if cam is not None:
            try:
                cam.close()
            except Exception:  # noqa: BLE001
                pass

    def start_stream(self) -> None:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            cam.start_stream(auto_calibrate=False)
        except (RTSPError, FrameError, CameraError, OSError) as exc:
            raise self._map_error(exc, "启动取流失败") from exc
        with self._lock:
            self._decoder = getattr(cam, "decoder", None)
            self._streaming = bool(getattr(getattr(cam, "rtsp", None), "opened", True))
            self._stream_error = None
            self._reset_video_stats_locked()

    def stop_stream(self) -> None:
        with self._lock:
            cam = self._cam
            decoder = self._decoder
            self._decoder = None
            self._streaming = False
            self._reset_video_stats_locked()
        if decoder is not None:
            try:
                decoder.stop()
            except Exception:  # noqa: BLE001
                pass
        if cam is not None:
            try:
                if getattr(cam, "rtsp", None) is not None:
                    cam.rtsp.video_handler = None
                    cam.rtsp.close()
            except Exception:  # noqa: BLE001
                pass
            video = getattr(cam, "video", None)
            if video is not None:
                try:
                    video.stop()
                except Exception:  # noqa: BLE001
                    pass

    def stream_health(self) -> dict[str, Any]:
        with self._lock:
            cam = self._cam
            streaming = self._streaming
            connection_id = self._connection_id
            error = self._stream_error
            device = self._device
            calibration = self._current_calibration_locked()
        result: dict[str, Any] = {
            "connected": cam is not None,
            "streaming": streaming,
            "error": error,
            "connection_id": connection_id,
            "mode": self._fps_mode,
            "device": device.to_dict() if device is not None else None,
            "calibration_version": calibration.version if calibration is not None else None,
        }
        if cam is not None:
            try:
                stats = dict(cam.rtsp.stats())
            except Exception:  # noqa: BLE001
                stats = {}
            result["rtsp"] = {
                key: (self._redact(value) if isinstance(value, str) else value)
                for key, value in stats.items()
            }
        result["video"] = self.video_health().to_dict()
        return result

    # ------------------------------------------------------------------ 配置/标定
    def read_config(self) -> CameraConfigSnapshot:
        with self._lock:
            cam = self._require_cam_locked()
        api = cam.api
        try:
            agc = api.get_agc() or {}
            palette = int(api.get_palette())
            low_raw, high_raw, stretch_on = api.get_stretch()
            osd = api.get_temp_osd() or {}
            emissivity_raw = int(api.get_emissivity())
            transmittance_raw = int(api.get_transmissivity())
            reflected_raw = int(api.get_reflected_temperature())
            ambient_raw = int(api.get_atmospheric_temperature())
            distance_raw = int(api.get_distance())
            temp_range = int(api.get_temperature_range())
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "读回相机配置失败") from exc
        focus = self._read_focus(cam)
        osd_enabled = any(bool(osd.get(key)) for key in
                          ("FrameEnable", "HighEnable", "LowEnable", "AvgEnable", "CenEnable"))
        warnings: list[str] = []
        if osd_enabled:
            warnings.append(
                "相机 OSD 已开启：保存图可能带测温数字/标题叠字，请关闭 OSD 后重新应用配置"
            )
        raw_readback = {
            "agc_mode": int(agc.get("mode", 0) or 0),
            "brightness": int(agc.get("brightness", 0) or 0),
            "contrast": int(agc.get("contrast", 0) or 0),
            "palette": palette,
            "stretch_low_raw": int(low_raw),
            "stretch_high_raw": int(high_raw),
            "stretch_switch": bool(stretch_on),
            "osd": osd,
            "emissivity": emissivity_raw,
            "transmittance": transmittance_raw,
            "reflected_temp": reflected_raw,
            "ambient_temp": ambient_raw,
            "distance": distance_raw,
            "temperature_range": temp_range,
            "focus": self._focus_raw(),
        }
        fingerprint = {
            "temperature_range": temp_range,
            "emissivity": emissivity_raw,
            "distance": distance_raw,
            "reflected_temp": reflected_raw,
            "ambient_temp": ambient_raw,
            "transmittance": transmittance_raw,
        }
        with self._lock:
            self._last_fingerprint = dict(fingerprint)
            device = self._device
        return CameraConfigSnapshot(
            captured_at_monotonic=time.monotonic(),
            captured_at_wall_iso=wall_iso(),
            source="device-readback",
            agc_mode={0: "manual", 1: "auto0", 2: "auto1"}.get(
                int(agc.get("mode", 0) or 0), "manual"),
            brightness=int(agc.get("brightness", 0) or 0),
            contrast=int(agc.get("contrast", 0) or 0),
            palette=palette,
            palette_name=PALETTES.get(palette, f"未知({palette})"),
            stretch_low_c=float(low_raw) / 10000.0,
            stretch_high_c=float(high_raw) / 10000.0,
            stretch_auto=not bool(stretch_on),
            osd_enabled=osd_enabled,
            emissivity=float(emissivity_raw) / 10000.0,
            transmittance=float(transmittance_raw) / 10000.0,
            reflected_temp_c=float(reflected_raw) / 10000.0,
            ambient_temp_c=float(ambient_raw) / 10000.0,
            distance_m=float(distance_raw) / 10000.0,
            temperature_range=temp_range,
            focus=focus,
            lens_focal_length_mm=self._cfg.lens_focal_length_mm,
            fingerprint=fingerprint,
            raw_readback=raw_readback,
            warnings=warnings,
            device=device,
        )

    def apply_config(self, settings: CameraSettings) -> CameraConfigSnapshot:
        problems = settings.validate()
        if problems:
            raise BackendError("相机配置非法: " + "; ".join(problems))
        if settings.osd_enabled:
            # 需求 §5：保存画面不得带测温数字/十字光标/时间标题等烧录叠字
            raise BackendError("保存图不得开启 OSD")
        with self._lock:
            cam = self._require_cam_locked()
        try:
            cam.configure_dataset(
                agc=settings.agc_mode,
                brightness=int(settings.brightness),
                contrast=int(settings.contrast),
                palette=int(settings.palette),
                stretch_low=float(settings.stretch_low_c),
                stretch_high=float(settings.stretch_high_c),
                stretch_auto=bool(settings.stretch_auto),
                osd=False,
                emissivity=float(settings.emissivity),
                transmittance=float(settings.transmittance),
                reflected_temp=float(settings.reflected_temp_c),
                ambient_temp=float(settings.ambient_temp_c),
                distance=float(settings.distance_m),
                temperature_range=int(settings.temperature_range),
            )
        except (ValueError, TypeError) as exc:
            raise BackendError(self._redact(f"相机拒绝配置: {exc}")) from exc
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "应用相机配置失败") from exc
        with self._lock:
            # SDK 的 configure_dataset 已令旧标定失效；本地缓存也一并清掉
            self._calibrations = {}
            self._last_fingerprint = None
        if settings.lens_focal_length_mm is not None:
            self._cfg.lens_focal_length_mm = settings.lens_focal_length_mm
        return self.read_config()

    def calibrate(self) -> CalibrationSnapshot:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            cal = cam.calibrate()
        except CalibrationError as exc:
            raise CalibrationFailedError(self._redact(f"标定失败: {exc}")) from exc
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "标定失败") from exc
        validation: dict[str, Any] | None = None
        reasons: list[str] = []
        try:
            validation = dict(cam.validate() or {})
        except Exception as exc:  # noqa: BLE001 - 校验失败不推翻已通过的标定，但要记录
            validation = {"ok": False, "error": self._redact(f"相机自校验不可用: {exc}")}
            reasons.append("相机自校验未通过或不可用")
        with self._lock:
            snapshot = CalibrationSnapshot.from_sdk(
                cal, validation=validation, quality_reasons=reasons
            )
            snapshot = self._remember_calibration_locked(snapshot)
            self._last_fingerprint = snapshot.fingerprint
        return snapshot

    def _remember_calibration_locked(self, snapshot: CalibrationSnapshot) -> CalibrationSnapshot:
        sdk_version = snapshot.version
        snapshot = replace(snapshot, version=sdk_version + self._calibration_version_offset)
        self._calibrations[sdk_version] = snapshot
        self._last_calibration_version = max(self._last_calibration_version, snapshot.version)
        return snapshot

    def validate(self) -> dict[str, Any]:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            return dict(cam.validate() or {})
        except CalibrationError as exc:
            raise CalibrationFailedError(self._redact(f"标定校验失败: {exc}")) from exc
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "标定校验失败") from exc

    # ------------------------------------------------------------------ 对焦
    def auto_focus(self, lenstype: int | None = None) -> FocusState:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            raw = cam.auto_focus(lenstype)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "自动聚焦失败") from exc
        with self._lock:
            self._auto_focus_calls += 1
            self._update_focus_from_raw(raw, locked=True)
            return self._focus_state_locked()

    def lock_focus(self) -> FocusState:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            raw = cam.lock_focus()
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "停止对焦电机失败") from exc
        with self._lock:
            self._update_focus_from_raw(raw, locked=True)
            return self._focus_state_locked()

    def get_focus(self) -> FocusState:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            raw = cam.get_focus()
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "读取聚焦位置失败") from exc
        with self._lock:
            self._update_focus_from_raw(raw)
            return self._focus_state_locked()

    def nudge_focus(self, shottype: int = 1, adjusttype: int = 1) -> FocusState:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            raw = cam.nudge_focus(int(shottype), int(adjusttype))
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "微调对焦失败") from exc
        with self._lock:
            self._update_focus_from_raw(raw)
            return self._focus_state_locked()

    def focus_preset(self, num: int) -> FocusState:
        with self._lock:
            cam = self._require_cam_locked()
        try:
            raw = cam.focus_preset(int(num))
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "调用对焦预置位失败") from exc
        with self._lock:
            self._update_focus_from_raw(raw, locked=False)
            return self._focus_state_locked()

    # ------------------------------------------------------------------ 温度帧
    def read_temp_frame(self, timeout: float = 2.0) -> TempFrame | None:
        with self._lock:
            cam = self._cam
            streaming = self._streaming
        if cam is None:
            raise ConnectionLostError("相机未连接")
        if not streaming:
            raise ConnectionLostError("取流未启动；请先 start_stream()")
        try:
            frame = cam.read_frame(timeout=float(timeout))
        except CalibrationError as exc:
            raise CalibrationFailedError(self._redact(f"读取温度帧时标定失败: {exc}")) from exc
        except FrameError as exc:
            message = self._redact(exc)
            if "超时" in message:
                return None
            if ("标定" in message) or ("测温参数" in message):
                raise CalibrationFailedError(message) from exc
            raise ConnectionLostError(message) from exc
        except RTSPError as exc:
            raise ConnectionLostError(self._redact(f"温度数据流中断: {exc}")) from exc
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc, "读取温度帧失败") from exc
        if frame is None:
            return None
        try:
            width = int(getattr(frame, "width", 640))
            height = int(getattr(frame, "height", 512))
            ad = np.frombuffer(frame.ad, dtype=np.uint16)
            if ad.size != width * height:
                raise ValueError(f"AD 数组长度 {ad.size} != {width}×{height}")
            ad = ad.reshape((height, width)).copy()
            ad.setflags(write=False)
        except Exception as exc:  # noqa: BLE001
            raise BackendError(self._redact(f"温度 AD 数组异常: {exc}")) from exc
        sdk_cal = frame.calibration
        with self._lock:
            connection_id = self._connection_id or ""
            snapshot = self._calibrations.get(int(getattr(sdk_cal, "version", 0)))
            if snapshot is None:
                snapshot = self._remember_calibration_locked(CalibrationSnapshot.from_sdk(sdk_cal))
            self._last_fingerprint = snapshot.fingerprint
        recv_monotonic = float(getattr(frame, "recv_ts", time.monotonic()))
        now_mono = time.monotonic()
        recv_wall = time.time() - max(0.0, now_mono - recv_monotonic)
        warnings: list[str] = []
        validation = snapshot.validation or {}
        if validation and validation.get("ok") is False:
            warnings.append("该标定版本自校验未通过：" + str(validation.get("error") or "未知原因"))
        return TempFrame(
            ad=ad,
            width=width,
            height=height,
            rtp_ts=int(getattr(frame, "rtp_ts", 0) or 0),
            recv_monotonic=recv_monotonic,
            recv_wall=recv_wall,
            recv_wall_iso=wall_iso(recv_wall),
            frame_seq=int(getattr(frame, "frame_id", 0) or 0),
            connection_id=connection_id,
            calibration=snapshot,
            source="camera-rtsp-data",
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------------ 视频帧
    def get_video_frame(self, timeout: float = 0.5) -> VideoFrame | None:
        with self._lock:
            source = self._video_source_locked()
            streaming = self._streaming
        if not streaming or source is None:
            return None
        try:
            record = source.get_latest_record(
                timeout=float(timeout), max_age=float(self._cfg.max_video_age_s)
            )
        except Exception:  # noqa: BLE001 - 断流/解码错误时按协议返回 None，健康状态另报
            return None
        if record is None:
            return None
        return self._record_to_video_frame(record)

    def get_video_frame_after(self, monotonic_ts: float,
                              timeout: float = 2.0) -> VideoFrame | None:
        with self._lock:
            source = self._video_source_locked()
            streaming = self._streaming
        if not streaming or source is None:
            return None
        try:
            record = source.get_frame_after_record(float(monotonic_ts), timeout=float(timeout))
        except Exception:  # noqa: BLE001
            return None
        if record is None:
            return None
        return self._record_to_video_frame(record)

    def video_health(self) -> VideoHealth:
        with self._lock:
            source = self._video_source_locked()
            streaming = self._streaming
            device = self._device
            frames = self._video_frames
            fps = self._video_fps_locked()
            error = self._stream_error
        width = device.width if device is not None else 640
        height = device.height if device is not None else 512
        if source is None:
            # 尚未开始取流（或已断开）不是错误：避免刚连接时界面误报“视频异常”。
            return VideoHealth(
                running=False,
                error=None if not streaming else (error or "视频源不可用"),
                latest_monotonic=0.0,
                fps=None,
                width=width,
                height=height,
                frames_received=frames,
            )
        try:
            health = dict(source.health() or {})
        except Exception:  # noqa: BLE001
            health = {}
        err = health.get("error")
        if err:
            err = self._redact(err)
        return VideoHealth(
            running=bool(health.get("running")) and bool(streaming),
            error=err,
            latest_monotonic=float(health.get("latest_ts") or 0.0),
            fps=fps,
            width=width,
            height=height,
            frames_received=frames,
        )

    def _record_to_video_frame(self, record: tuple[bytes, float, int]) -> VideoFrame:
        data, ts, seq = record
        ts = float(ts)
        now_mono = time.monotonic()
        recv_wall = time.time() - max(0.0, now_mono - ts)
        with self._lock:
            device = self._device
            connection_id = self._connection_id or ""
            self._video_frames += 1
            self._video_seq = max(self._video_seq, int(seq))
            self._video_marks.append((ts, int(seq)))
            while len(self._video_marks) > 2 and now_mono - self._video_marks[0][0] > 3.0:
                self._video_marks.popleft()
        frame = VideoFrame(
            rgb=bytes(data),
            width=device.width if device is not None else 640,
            height=device.height if device is not None else 512,
            recv_monotonic=ts,
            recv_wall=recv_wall,
            recv_wall_iso=wall_iso(recv_wall),
            seq=int(seq),
            connection_id=connection_id,
            image_source="camera",
        )
        with self._lock:
            self._last_video = frame
        return frame

    def _video_source_locked(self):
        cam = self._cam
        if cam is None:
            return None
        if self._fps_mode == "tap":
            return getattr(cam, "decoder", None) or self._decoder
        return getattr(cam, "video", None)

    def _video_fps_locked(self) -> float | None:
        if len(self._video_marks) < 2:
            return None
        first_ts, first_seq = self._video_marks[0]
        last_ts, last_seq = self._video_marks[-1]
        span = last_ts - first_ts
        delta = last_seq - first_seq
        if span >= 0.2 and delta > 0:
            return round(delta / span, 2)
        return None

    def _reset_video_stats_locked(self) -> None:
        self._video_marks.clear()
        self._video_frames = 0
        self._video_seq = 0
        self._last_video = None

    # ------------------------------------------------------------------ 内部：标定缓存
    def _current_calibration_locked(self) -> CalibrationSnapshot | None:
        if not self._calibrations:
            return None
        return self._calibrations[max(self._calibrations)]

    # ------------------------------------------------------------------ 内部：设备/对焦/异常
    def _require_cam_locked(self) -> AT600P:
        if self._cam is None:
            raise BackendError("相机未连接；请先 connect()")
        return self._cam

    def _redact(self, text: Any) -> str:
        return redact(str(text), self._secrets)

    def _map_error(self, exc: BaseException, action: str = "") -> BackendError:
        message = self._redact(exc)
        if action:
            message = f"{action}: {message}"
        if isinstance(exc, CalibrationError):
            return CalibrationFailedError(message)
        if isinstance(exc, (RTSPError, FrameError)):
            return ConnectionLostError(message)
        return BackendError(message)

    @staticmethod
    def _jsonable(value: Any) -> Any:
        if value is None or isinstance(value, (int, float, str, bool)):
            return value
        return str(value)

    def _device_from_raw(self, raw: dict[str, Any]) -> DeviceInfo:
        def _int(value: Any, default: int) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        serial = str(raw.get("sn") or "").replace("\x00", "").strip() or None
        part_number = str(raw.get("pn") or "").replace("\x00", "").strip() or None
        extra = {
            "raw_device": {key: self._jsonable(value) for key, value in raw.items()},
            "note": (
                "FPA/核心温度原始值单位未确认（相机 API 未给出单位），"
                "未换算进 fpa_temp_c/core_temp_c，仅保留 raw_device"
            ),
        }
        return DeviceInfo(
            host=self._cfg.host,
            serial=serial,
            part_number=part_number,
            model="AT600P",
            width=_int(raw.get("width"), 640),
            height=_int(raw.get("height"), 512),
            fpa_temp_c=None,
            core_temp_c=None,
            extra=extra,
        )

    def _read_focus(self, cam: AT600P) -> FocusState:
        try:
            raw = cam.get_focus()
            with self._lock:
                self._update_focus_from_raw(raw)
        except Exception as exc:  # noqa: BLE001 - 配置读回不因聚焦读取失败而失败
            with self._lock:
                self._focus_read_error = self._redact(f"读取聚焦位置失败: {exc}")
        with self._lock:
            return self._focus_state_locked()

    def _update_focus_from_raw(self, raw: Any,
                               locked: bool | None = None) -> None:
        """更新对焦缓存；``locked`` 为 None 表示保持原“已停电机”标记。"""
        if isinstance(raw, dict):
            position = raw.get("position")
            if isinstance(position, (int, float)):
                self._focus_position = int(position)
            journey = raw.get("journey")
            if isinstance(journey, dict):
                self._focus_journey = dict(journey)
            if raw.get("position") is not None:
                self._focus_read_error = None
        elif isinstance(raw, (int, float)):
            self._focus_position = int(raw)
        if locked is True:
            self._focus_locked = True
            self._locked_at_iso = wall_iso()
        elif locked is False:
            self._focus_locked = False
            self._locked_at_iso = None

    def _focus_raw(self) -> dict[str, Any]:
        return {
            "position": self._focus_position,
            "journey": dict(self._focus_journey) if self._focus_journey else None,
            "locked": self._focus_locked,
            "locked_at_iso": self._locked_at_iso,
            "auto_focus_calls": self._auto_focus_calls,
        }

    def _focus_state_locked(self) -> FocusState:
        note = FOCUS_CAVEAT
        if self._cfg.focus_note:
            note = note + "；现场备注：" + str(self._cfg.focus_note)
        if self._focus_read_error:
            note = note + "；" + self._focus_read_error
        return FocusState(
            motor_position=self._focus_position,
            journey=dict(self._focus_journey) if self._focus_journey else None,
            locked=bool(self._focus_locked),
            locked_at_iso=self._locked_at_iso,
            auto_focus_calls=self._auto_focus_calls,
            note=note,
        )


__all__ = ["FOCUS_CAVEAT", "RealBackend"]
