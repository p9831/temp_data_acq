"""相机、温度帧、标定和受试者资料的数据类型。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .util import wall_iso


# --------------------------------------------------------------------------- 受试者
#: 年龄/身高/体重的合理性检查范围（超出范围拒绝保存；留空 = 缺失）
AGE_RANGE = (5, 120)
HEIGHT_RANGE_CM = (80.0, 250.0)
WEIGHT_RANGE_KG = (20.0, 300.0)

#: 性别编码与显示名；空 = 未填写，``undisclosed`` = 明确不愿透露
SEX_OPTIONS: tuple[tuple[str, str], ...] = (
    ("male", "男"),
    ("female", "女"),
    ("other", "其他"),
    ("undisclosed", "不愿透露"),
)
SEX_LABELS = dict(SEX_OPTIONS)


def bmi_value(height_cm: float | None, weight_kg: float | None) -> float | None:
    """BMI = 体重 kg / 身高 m 的平方；缺一项返回 ``None``（显式缺失，不猜）。"""
    if height_cm is None or weight_kg is None:
        return None
    try:
        height_m = float(height_cm) / 100.0
        if height_m <= 0:
            return None
        return float(weight_kg) / (height_m * height_m)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


@dataclass(frozen=True)
class SubjectProfile:
    """按匿名受试者编号保存的档案（跨 session 复用）。

    档案是可修正的；每个 session 开始时另存一份不可变快照，历史 session 永远
    指向当时使用的值。缺失字段显式为 ``None``，不默认成 0 或中性值。
    """

    subject_id: str
    age: int | None = None
    sex: str | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    notes: str = ""
    created_iso: str | None = None
    updated_iso: str | None = None
    source: str = "manual"

    # ------------------------------------------------------------ 派生值
    def bmi(self) -> float | None:
        return bmi_value(self.height_cm, self.weight_kg)

    def bmi_display(self) -> str:
        value = self.bmi()
        return "—" if value is None else f"{value:.1f}"

    def sex_label(self) -> str:
        if not self.sex:
            return "未填写"
        return SEX_LABELS.get(str(self.sex), str(self.sex))

    def missing_fields(self) -> list[str]:
        missing: list[str] = []
        if not self.subject_id:
            missing.append("subject_id")
        if self.age is None:
            missing.append("age")
        if not self.sex:
            missing.append("sex")
        if self.height_cm is None:
            missing.append("height_cm")
        if self.weight_kg is None:
            missing.append("weight_kg")
        if self.bmi() is None:
            missing.append("bmi")
        return missing

    # ------------------------------------------------------------ 校验
    def validate(self) -> list[str]:
        errors: list[str] = []
        subject_id = str(self.subject_id or "").strip()
        if not subject_id:
            errors.append("受试者编号不能为空")
        elif len(subject_id) > 64:
            errors.append("受试者编号最多 64 个字符")
        if self.age is not None:
            if not isinstance(self.age, int) or isinstance(self.age, bool):
                errors.append("年龄必须是整数")
            elif not (AGE_RANGE[0] <= self.age <= AGE_RANGE[1]):
                errors.append(f"年龄必须在 {AGE_RANGE[0]}~{AGE_RANGE[1]} 岁之间")
        if self.sex is not None and str(self.sex) not in SEX_LABELS:
            errors.append(f"性别编码无效: {self.sex!r}")
        if self.height_cm is not None:
            try:
                height = float(self.height_cm)
            except (TypeError, ValueError):
                errors.append("身高必须是数字")
            else:
                if not (HEIGHT_RANGE_CM[0] <= height <= HEIGHT_RANGE_CM[1]):
                    errors.append(
                        f"身高必须在 {HEIGHT_RANGE_CM[0]:g}~{HEIGHT_RANGE_CM[1]:g} cm 之间"
                    )
        if self.weight_kg is not None:
            try:
                weight = float(self.weight_kg)
            except (TypeError, ValueError):
                errors.append("体重必须是数字")
            else:
                if not (WEIGHT_RANGE_KG[0] <= weight <= WEIGHT_RANGE_KG[1]):
                    errors.append(
                        f"体重必须在 {WEIGHT_RANGE_KG[0]:g}~{WEIGHT_RANGE_KG[1]:g} kg 之间"
                    )
        return errors

    def normalized(self) -> "SubjectProfile":
        """去空白、统一数值类型；不修改原始身高/体重（只转 float）。"""
        age = self.age
        if isinstance(age, bool):
            age = None
        elif age is not None:
            try:
                age = int(age)
            except (TypeError, ValueError):
                age = None
        height = None if self.height_cm is None else float(self.height_cm)
        weight = None if self.weight_kg is None else float(self.weight_kg)
        sex = str(self.sex).strip() if self.sex else None
        if sex == "":
            sex = None
        return SubjectProfile(
            subject_id=str(self.subject_id or "").strip(),
            age=age,
            sex=sex,
            height_cm=height,
            weight_kg=weight,
            notes=str(self.notes or "").strip(),
            created_iso=self.created_iso,
            updated_iso=self.updated_iso,
            source=str(self.source or "manual"),
        )

    # ------------------------------------------------------------ 序列化
    def to_dict(self) -> dict[str, Any]:
        bmi = self.bmi()
        return {
            "subject_id": str(self.subject_id or "").strip(),
            "age": self.age,
            "sex": self.sex,
            "sex_label": self.sex_label(),
            "height_cm": self.height_cm,
            "weight_kg": self.weight_kg,
            "bmi": None if bmi is None else round(bmi, 1),
            "bmi_raw": bmi,
            "bmi_formula": "weight_kg / (height_cm / 100) ** 2",
            "notes": self.notes,
            "created_iso": self.created_iso,
            "updated_iso": self.updated_iso,
            "source": self.source,
            "missing_fields": self.missing_fields(),
            "height_weight_raw_preserved": True,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, *, subject_id: str | None = None) -> "SubjectProfile":
        data = dict(data or {})
        raw_age = data.get("age")
        if raw_age in (None, ""):
            age = None
        else:
            try:
                age = int(float(raw_age))
            except (TypeError, ValueError):
                age = None
        return cls(
            subject_id=str(subject_id or data.get("subject_id") or "").strip(),
            age=age,
            sex=(str(data.get("sex")).strip() if data.get("sex") not in (None, "") else None),
            height_cm=_opt_float(data.get("height_cm")),
            weight_kg=_opt_float(data.get("weight_kg")),
            notes=str(data.get("notes") or ""),
            created_iso=(str(data.get("created_iso")) if data.get("created_iso") else None),
            updated_iso=(str(data.get("updated_iso")) if data.get("updated_iso") else None),
            source=str(data.get("source") or "manual"),
        )

    def snapshot(self, *, now_iso: str | None = None, source: str | None = None) -> dict[str, Any]:
        """生成 session 级不可变快照（含 BMI 与缺失字段说明）。"""
        payload = self.to_dict()
        payload["snapshot_time_iso"] = now_iso or wall_iso()
        payload["source"] = source or self.source
        payload["snapshot_version"] = 1
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        payload["snapshot_id"] = "subj_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        return payload


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- 设备
@dataclass(frozen=True)
class DeviceInfo:
    host: str
    serial: str | None = None
    part_number: str | None = None
    model: str = "AT600P"
    width: int = 640
    height: int = 512
    fpa_temp_c: float | None = None
    core_temp_c: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "serial": self.serial,
            "part_number": self.part_number,
            "model": self.model,
            "width": self.width,
            "height": self.height,
            "fpa_temp_c": self.fpa_temp_c,
            "core_temp_c": self.core_temp_c,
            **({"extra": self.extra} if self.extra else {}),
        }


@dataclass(frozen=True)
class FocusState:
    """聚焦状态。注意：``locked`` 只表示已调用停止电机，不等同于永久禁用自动对焦。"""

    motor_position: int | None = None
    journey: dict[str, Any] | None = None
    locked: bool = False
    locked_at_iso: str | None = None
    auto_focus_calls: int = 0
    note: str = (
        "lock_focus() 只调用 StopFocusMotorRotate 并读回位置；"
        "停止电机不自动等于永久禁用所有自动对焦行为，需实机观察确认。"
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "motor_position": self.motor_position,
            "journey": self.journey,
            "locked": self.locked,
            "locked_at_iso": self.locked_at_iso,
            "auto_focus_calls_during_session": self.auto_focus_calls,
            "note": self.note,
        }


# --------------------------------------------------------------------------- 标定
@dataclass(frozen=True)
class CalibrationSnapshot:
    """AD→°C 线性标定 ``T = a*AD + b`` 的不可变快照（含质量指标与配置指纹）。"""

    a: float
    b: float
    version: int
    timestamp: float
    timestamp_iso: str
    residual_mae: float = 0.0
    residual_max: float = 0.0
    n_points: int = 0
    ad_span: float = 0.0
    temp_span: float = 0.0
    fingerprint: dict[str, Any] | None = None
    method: str = (
        "linear least-squares fit: T = a*AD + b, anchors are camera region mean "
        "temperatures (GetTpcTemperatureArray) for matching image regions"
    )
    limitations: str = (
        "逐像元温度不是厂商开放的绝对温度真值，而是由相机自身区域温度标定得到的线性换算；"
        "无黑体时绝对精度上限为相机自身标定（手册 ±0.3~0.6°C），不宣称更高精度。"
    )
    validation: dict[str, Any] | None = None
    quality_reasons: list[str] = field(default_factory=list)
    calibration_id: str | None = None  # 由持久化层分配后回填副本

    @classmethod
    def from_sdk(cls, cal: Any, *, validation: dict | None = None,
                 quality_reasons: list[str] | None = None,
                 calibration_id: str | None = None) -> "CalibrationSnapshot":
        ts = float(getattr(cal, "timestamp", 0.0) or 0.0)
        return cls(
            a=float(cal.a),
            b=float(cal.b),
            version=int(getattr(cal, "version", 0) or 0),
            timestamp=ts,
            timestamp_iso=wall_iso(ts) if ts else "",
            residual_mae=float(getattr(cal, "residual_mae", 0.0) or 0.0),
            residual_max=float(getattr(cal, "residual_max", 0.0) or 0.0),
            n_points=int(getattr(cal, "n_points", 0) or 0),
            ad_span=float(getattr(cal, "ad_span", 0.0) or 0.0),
            temp_span=float(getattr(cal, "temp_span", 0.0) or 0.0),
            fingerprint=dict(getattr(cal, "fingerprint", {}) or {}) or None,
            validation=validation,
            quality_reasons=list(quality_reasons or []),
            calibration_id=calibration_id,
        )

    def with_id(self, calibration_id: str) -> "CalibrationSnapshot":
        return CalibrationSnapshot(
            **{**self.__dict__, "calibration_id": calibration_id}
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "calibration_id": self.calibration_id,
            "version": self.version,
            "a": self.a,
            "b": self.b,
            "residual_mae": round(self.residual_mae, 6),
            "residual_max": round(self.residual_max, 6),
            "n_points": self.n_points,
            "ad_span": round(self.ad_span, 3),
            "temp_span": round(self.temp_span, 4),
            "fingerprint": self.fingerprint,
            "timestamp": self.timestamp,
            "timestamp_iso": self.timestamp_iso,
            "method": self.method,
            "limitations": self.limitations,
            "validation": self.validation,
            "quality_reasons": self.quality_reasons,
        }


# --------------------------------------------------------------------------- 帧
@dataclass(frozen=True)
class TempFrame:
    """一帧完整的逐像元温度数据（AD 来自同一温度数据帧）。"""

    ad: np.ndarray               # uint16, shape=(height, width)，只读
    width: int
    height: int
    rtp_ts: int                  # 数据轨 RTP 源时间戳（90kHz 时钟）
    recv_monotonic: float        # time.monotonic() 接收时刻
    recv_wall: float             # 接收时的 Unix 墙钟
    recv_wall_iso: str
    frame_seq: int               # 本连接内递增帧序号（重连后重置）
    connection_id: str           # 连接实例 ID（重连/重启后不同）
    calibration: CalibrationSnapshot
    source: str = "camera-rtsp-data"
    warnings: tuple[str, ...] = ()

    def temps_f32(self) -> np.ndarray:
        """float32 H×W 温度矩阵（°C），不取整、不归一化。"""
        return np.asarray(self.ad, dtype=np.float32) * np.float32(self.calibration.a) + np.float32(self.calibration.b)

    def stats(self) -> dict[str, float]:
        t = self.temps_f32()
        return {
            "min": float(np.min(t)),
            "max": float(np.max(t)),
            "avg": float(np.mean(t)),
            "center": float(t[self.height // 2, self.width // 2]),
        }

    def key(self) -> tuple[str, int, int]:
        """用于去重的源帧键：连接 + 帧序号 + RTP 时间戳。"""
        return (self.connection_id, self.frame_seq, self.rtp_ts)

    def age_s(self, now: float | None = None) -> float:
        import time

        return (time.monotonic() if now is None else now) - self.recv_monotonic


@dataclass(frozen=True)
class VideoFrame:
    """相机渲染的一帧无叠字伪彩画面（RGB24）。"""

    rgb: bytes
    width: int
    height: int
    recv_monotonic: float
    recv_wall: float
    recv_wall_iso: str
    seq: int
    connection_id: str
    image_source: str = "camera"   # camera = 相机 H265 渲染帧；render = 温度自渲染

    def age_s(self, now: float | None = None) -> float:
        import time

        return (time.monotonic() if now is None else now) - self.recv_monotonic


@dataclass(frozen=True)
class VideoHealth:
    running: bool
    error: str | None = None
    latest_monotonic: float = 0.0
    fps: float | None = None
    width: int = 640
    height: int = 512
    frames_received: int = 0

    def age_s(self, now: float | None = None) -> float | None:
        import time

        if not self.latest_monotonic:
            return None
        return (time.monotonic() if now is None else now) - self.latest_monotonic

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "error": self.error,
            "fps": self.fps,
            "age_s": self.age_s(),
            "frames_received": self.frames_received,
        }


# --------------------------------------------------------------------------- 相机配置
@dataclass(frozen=True)
class CameraConfigSnapshot:
    """相机实际读回的配置（用于 camera_configs/<id>.json 和指纹）。"""

    captured_at_monotonic: float
    captured_at_wall_iso: str
    source: str = "device-readback"
    agc_mode: str = "manual"
    brightness: int = 224
    contrast: int = 146
    palette: int = 4
    palette_name: str = "铁红"
    stretch_low_c: float = 20.0
    stretch_high_c: float = 40.0
    stretch_auto: bool = False
    osd_enabled: bool = False
    emissivity: float = 1.0
    transmittance: float = 1.0
    reflected_temp_c: float = 25.0
    ambient_temp_c: float = 25.0
    distance_m: float = 2.0
    temperature_range: int = 0
    focus: FocusState = field(default_factory=FocusState)
    lens_focal_length_mm: float | None = None
    fingerprint: dict[str, Any] = field(default_factory=dict)
    raw_readback: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    device: DeviceInfo | None = None
    config_id: str | None = None  # 持久化层分配

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_id": self.config_id,
            "captured_at_monotonic": self.captured_at_monotonic,
            "captured_at_wall_iso": self.captured_at_wall_iso,
            "source": self.source,
            "display": {
                "agc_mode": self.agc_mode,
                "brightness": self.brightness,
                "contrast": self.contrast,
                "palette": self.palette,
                "palette_name": self.palette_name,
                "stretch_low_c": self.stretch_low_c,
                "stretch_high_c": self.stretch_high_c,
                "stretch_auto": self.stretch_auto,
                "osd_enabled": self.osd_enabled,
            },
            "measurement": {
                "emissivity": self.emissivity,
                "transmittance": self.transmittance,
                "reflected_temp_c": self.reflected_temp_c,
                "ambient_temp_c": self.ambient_temp_c,
                "distance_m": self.distance_m,
                "temperature_range": self.temperature_range,
            },
            "focus": self.focus.to_dict(),
            "lens_focal_length_mm": self.lens_focal_length_mm,
            "fingerprint": self.fingerprint,
            "raw_readback": self.raw_readback,
            "warnings": self.warnings,
            "device": self.device.to_dict() if self.device else None,
        }

    def measurement_fingerprint(self) -> dict[str, Any]:
        """影响测温/标定的参数子集（与 SDK fingerprint 字段保持一致）。"""
        return {
            "temperature_range": self.temperature_range,
            "emissivity": self.emissivity,
            "distance": self.distance_m,
            "reflected_temp": self.reflected_temp_c,
            "ambient_temp": self.ambient_temp_c,
            "transmittance": self.transmittance,
        }


@dataclass(frozen=True)
class CameraSettings:
    """操作员修改的完整相机配置；应用后必须重新读回实际值。"""

    agc_mode: str = "manual"
    brightness: int = 224
    contrast: int = 146
    palette: int = 4
    stretch_low_c: float = 20.0
    stretch_high_c: float = 40.0
    stretch_auto: bool = False
    osd_enabled: bool = False
    emissivity: float = 1.0
    transmittance: float = 1.0
    reflected_temp_c: float = 25.0
    ambient_temp_c: float = 25.0
    distance_m: float = 2.0
    temperature_range: int = 0
    lens_focal_length_mm: float | None = None

    @classmethod
    def from_snapshot(cls, snap: CameraConfigSnapshot) -> "CameraSettings":
        return cls(
            agc_mode=snap.agc_mode,
            brightness=snap.brightness,
            contrast=snap.contrast,
            palette=snap.palette,
            stretch_low_c=snap.stretch_low_c,
            stretch_high_c=snap.stretch_high_c,
            stretch_auto=snap.stretch_auto,
            osd_enabled=snap.osd_enabled,
            emissivity=snap.emissivity,
            transmittance=snap.transmittance,
            reflected_temp_c=snap.reflected_temp_c,
            ambient_temp_c=snap.ambient_temp_c,
            distance_m=snap.distance_m,
            temperature_range=snap.temperature_range,
            lens_focal_length_mm=snap.lens_focal_length_mm,
        )

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.agc_mode not in ("manual", "auto0", "auto1"):
            errors.append("agc_mode 只能是 manual/auto0/auto1")
        if not (0 <= int(self.brightness) <= 255):
            errors.append("brightness 必须在 0~255")
        if not (0 <= int(self.contrast) <= 255):
            errors.append("contrast 必须在 0~255")
        if int(self.palette) < 0:
            errors.append("palette 必须 >= 0")
        if not (self.stretch_low_c < self.stretch_high_c):
            errors.append("显示温宽 low 必须小于 high")
        if not (0.01 <= float(self.emissivity) <= 1.0):
            errors.append("发射率必须在 0.01~1.0")
        if not (0.01 <= float(self.transmittance) <= 1.0):
            errors.append("透过率必须在 0.01~1.0")
        if float(self.distance_m) < 0.01:
            errors.append("距离必须 >= 0.01 m")
        if not (-40 <= float(self.reflected_temp_c) <= 300):
            errors.append("反射温度超出 -40~300°C")
        if not (-40 <= float(self.ambient_temp_c) <= 300):
            errors.append("环境温度超出 -40~300°C")
        if int(self.temperature_range) < 0:
            errors.append("测温量程必须 >= 0")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CameraSettings":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


# --------------------------------------------------------------------------- 录像
