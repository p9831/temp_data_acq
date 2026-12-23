"""Camera lifecycle and shutter frame validation for winter P1 v2."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from .hub import CameraHub
from .models import (
    CalibrationSnapshot, CameraConfigSnapshot, CameraSettings, DeviceInfo,
    FocusState, TempFrame, VideoFrame,
)
from .util import free_disk_bytes, redact


class ControllerError(RuntimeError):
    pass


class AcquisitionController:
    def __init__(self, config, *, backend):
        self.config = config
        self._backend = backend
        self._hub = None
        self._connected = False
        self._shutdown = False
        self._calibration = None
        self._calibration_ok = False
        self._calibration_error = None
        self._config_snapshot = None
        self._lock = threading.RLock()
        self._action_lock = threading.RLock()

    @property
    def connected(self) -> bool:
        return self._connected

    def _redact(self, error) -> str:
        return redact(error, [self.config.camera.password])

    def _on_calibration(self, snapshot: CalibrationSnapshot) -> None:
        with self._lock:
            self._calibration = snapshot
            self._calibration_ok = True
            self._calibration_error = None

    def _invalidate_calibration(self, reason: str) -> None:
        with self._lock:
            self._calibration = None
            self._calibration_ok = False
            self._calibration_error = reason

    def connect(self) -> DeviceInfo:
        with self._action_lock:
            if self._shutdown or self._connected:
                raise ControllerError("控制器已关闭或相机已经连接")
            backend = self._backend
            try:
                device = backend.connect()
                backend.start_stream()
                try:
                    self._on_calibration(backend.calibrate())
                except Exception as exc:
                    self._invalidate_calibration(self._redact(f"温度标定未通过：{exc}"))
                self._config_snapshot = backend.read_config()
                if self.config.camera.lock_focus_on_connect:
                    try:
                        backend.lock_focus()
                        self._config_snapshot = backend.read_config()
                    except Exception as exc:
                        self._config_snapshot.warnings.append(self._redact(f"锁定对焦失败：{exc}"))
                self._hub = CameraHub(backend)
                self._hub.add_calibration_listener(self._on_calibration)
                self._hub.start()
                self._connected = True
                return device
            except Exception as exc:
                self.disconnect()
                raise ControllerError(self._redact(f"连接相机失败：{exc}")) from exc

    def disconnect(self) -> None:
        with self._action_lock:
            self._connected = False
            if self._hub is not None:
                self._hub.stop()
                self._hub = None
            try:
                self._backend.disconnect()
            finally:
                self._config_snapshot = None
                self._invalidate_calibration("尚未连接相机")

    def shutdown(self) -> None:
        with self._action_lock:
            if not self._shutdown:
                self.disconnect()
                self._shutdown = True

    def ready(self) -> tuple[bool, str]:
        with self._lock:
            if not self.connected or self._config_snapshot is None:
                return False, "尚未连接相机或读取配置"
            if self._config_snapshot.osd_enabled:
                return False, "请先关闭相机 OSD"
            if not self._calibration_ok:
                return False, self._calibration_error or "温度标定未通过"
        root = Path(self.config.output_root)
        free = free_disk_bytes(root)
        if free is not None and free < int(self.config.storage.disk_stop_gb * 1024 ** 3):
            return False, f"磁盘剩余空间不足（{free / 1024 ** 3:.1f} GB）"
        try:
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=root) as probe:
                probe.write(b"ok")
        except OSError as exc:
            return False, f"输出目录不可写：{exc}"
        return True, "就绪"

    def _connected_backend(self):
        if not self.connected:
            raise ControllerError("尚未连接相机")
        return self._backend

    def read_camera_config(self) -> CameraConfigSnapshot:
        with self._action_lock:
            snapshot = self._connected_backend().read_config()
            with self._lock:
                self._config_snapshot = snapshot
            return snapshot

    def apply_camera_settings(self, settings: CameraSettings) -> CameraConfigSnapshot:
        with self._action_lock:
            backend = self._connected_backend()
            if problems := settings.validate():
                raise ControllerError("配置无效：" + "，".join(problems))
            hub = self._hub
            if not hub.pause_reading():
                hub.resume_reading()
                raise ControllerError("无法暂停温度读取，未写入相机配置")
            hub.clear()
            self._invalidate_calibration("相机配置已变更或写入失败，请重新标定")
            self._config_snapshot = None
            snapshot = backend.apply_config(settings)
            self._config_snapshot = snapshot
            return snapshot

    def recalibrate(self) -> CalibrationSnapshot:
        with self._action_lock:
            backend = self._connected_backend()
            hub = self._hub
            if not hub.pause_reading():
                hub.resume_reading()
                raise ControllerError("无法暂停温度读取，无法标定")
            hub.clear()
            try:
                snapshot = backend.calibrate()
                config = backend.read_config()
                if snapshot.fingerprint != config.fingerprint:
                    raise ControllerError("配置和新标定的指纹不一致")
                self._config_snapshot = config
                self._on_calibration(snapshot)
                return snapshot
            except Exception as exc:
                self._invalidate_calibration(self._redact(f"重新标定失败：{exc}"))
                raise
            finally:
                hub.resume_reading()

    def refocus(self, action: str, **kwargs) -> FocusState:
        with self._action_lock:
            backend = self._connected_backend()
            if action == "auto":
                return backend.auto_focus(kwargs.get("lenstype"))
            if action == "lock":
                return backend.lock_focus()
            if action == "nudge":
                return backend.nudge_focus(kwargs.get("shottype", 1), kwargs.get("adjusttype", 1))
            if action == "preset":
                return backend.focus_preset(int(kwargs.get("num", 1)))
            raise ControllerError(f"未知对焦动作：{action}")

    def latest_preview(self) -> VideoFrame | None:
        if self.connected:
            try:
                return self._backend.get_video_frame(timeout=0.02)
            except Exception:
                return None
        return None

    def _validate_temp_frame(self, frame: TempFrame) -> tuple[bool, str]:
        with self._lock:
            calibration = self._calibration
            calibration_ok = self._calibration_ok
        if not calibration_ok or calibration is None:
            return False, "温度标定无效或未通过，拒绝写入看似正常的温度"
        if frame.calibration.version != calibration.version:
            return False, (f"温度帧标定版本 {frame.calibration.version} 不是当前版本 "
                           f"{calibration.version}（可能刚刚重新标定），拒绝写入")
        if (frame.calibration.fingerprint or {}) != (calibration.fingerprint or {}):
            return False, "温度帧标定指纹与当前测温配置不一致，拒绝写入"
        return True, ""

    def p1_shutter_config(self) -> CameraConfigSnapshot:
        """读取快门组的实际配置，检查 OSD 及其与当前标定的关系。"""
        config = self.read_camera_config()
        with self._lock:
            cal = self._calibration
            if config.osd_enabled:
                raise ControllerError("请先关闭相机 OSD")
            if not self._calibration_ok or cal is None or cal.fingerprint != config.fingerprint:
                raise ControllerError("当前配置与标定不一致，请重新标定")
        return config

    def p1_shutter_frame(self, after: float, config: CameraConfigSnapshot) -> tuple[TempFrame, dict]:
        """从唯一温度读取者的缓存取触发后新帧，另核对相机视频接收时间。"""
        with self._action_lock:
            hub, backend = self._hub, self._backend
            if not hub or not backend or not self._connected:
                raise ControllerError("相机温度流未连接")
            frame = hub.wait_for_frame_after(after, timeout=1.5)
            if frame is None or frame.age_s() > self.config.camera.max_temp_age_s:
                raise ControllerError("等待触发后的新温度帧超时")
            ok, reason = self._validate_temp_frame(frame)
            if (not ok or frame.calibration.fingerprint != config.fingerprint
                    or frame.connection_id != backend.connection_id
                    or (frame.calibration.validation or {}).get("ok") is False):
                raise ControllerError(reason or "源帧连接或标定证据无效")
            limit = self.config.camera.max_pair_delta_s
            evidence = {"status": "video_unavailable", "max_delta_s": limit}
            try:
                video = backend.get_video_frame_after(frame.recv_monotonic,
                                                      timeout=self.config.camera.pair_timeout_s)
                if video is not None:
                    delta = video.recv_monotonic - frame.recv_monotonic
                    valid = (0 <= delta <= limit and video.connection_id == frame.connection_id
                             and video.age_s() <= self.config.camera.max_video_age_s
                             and (video.width, video.height) == (frame.width, frame.height)
                             and len(video.rgb) == video.width * video.height * 3)
                    evidence.update(status="near_receive_time" if valid else "video_mismatch",
                                    delta_s=delta, video_seq=video.seq,
                                    video_connection_id=video.connection_id, video_recv_iso=video.recv_wall_iso,
                                    video_recv_monotonic=video.recv_monotonic, video_width=video.width,
                                    video_height=video.height)
            except Exception as exc:
                evidence["reason"] = self._redact(exc)
            return frame, evidence
