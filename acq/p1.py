from __future__ import annotations
import math
import re
import unicodedata
import uuid
from datetime import datetime
from typing import Any
from .util import wall_iso


ENV_WINDOW_S = 60.0


QUICK_FORM = "winter_p1_quick_2"


ENV_FIELDS = {"air_temp_c": ("空气温度", -40, 80), "rh_pct": ("相对湿度", 0, 100),
              "globe_temp_c": ("黑球温度", -40, 120), "wind_speed_ms": ("风速", 0, 30)}


DURATION_FIELDS = {"room_duration": "进入本室时长", "entry_duration": "最近从室外进楼时长",
                   "glasses_removed": "摘眼镜时长", "mask_removed": "摘口罩时长"}


BUILDING_STAY = {
    "lt_5": ("＜5 min", "[0,5)"),
    "5_to_15": ("5–15 min", "[5,15)"),
    "15_to_30": ("15–30 min", "[15,30)"),
    "30_plus": ("≥30 min", "[30,+∞)"),
    "unknown": ("不详", None),
}


HISTORY_OPTIONS = {
    "previous_space": ("上一个空间", ("室外", "其他室内", "本室")),
    "activity": ("近 15 分钟活动", ("静坐", "一般步行", "较剧烈")),
    "sweat": ("出汗", ("有", "无")),
    "drink": ("近 10 分钟冷热饮", ("冷饮", "热饮", "两者都有", "无")),
    "thickness": ("穿着厚度", ("薄", "中", "厚")),
    "outerwear": ("外套穿着", ("穿着", "未穿着")),
    "glasses": ("近期眼镜", ("当前戴着", "近期摘除", "未戴")),
    "mask": ("近期口罩", ("当前戴着", "近期摘除", "未戴")),
    "direct_air": ("直吹", ("有", "无")),
    "direct_sun": ("直晒", ("有", "无")),
}


def aware_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def location_key(location: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", location).split()).casefold()


def capture_setup(location: str, distance_m: Any, previous: dict | None = None, *,
                  now: datetime | None = None) -> dict:
    location = str(location or "").strip()
    distance = finite(distance_m)
    if not location or distance is None or distance <= 0:
        raise ValueError("请填写采集地点和大于 0 的实际拍摄距离")
    key = location_key(location)
    day = (now or datetime.now().astimezone()).date()
    site_id = "site-" + uuid.uuid5(uuid.NAMESPACE_URL, f"reverseTAS/winter-p1/location/{key}").hex
    batch = previous or {}
    if (batch.get("site_id"), batch.get("distance_m"), batch.get("batch_date")) != (
            site_id, distance, day.isoformat()):
        batch_id = f"P1-{day:%Y%m%d}-{uuid.uuid4().hex[:12]}"
    else:
        batch_id = batch["batch_id"]
    return {"location": location, "distance_m": distance, "site_id": site_id,
            "batch_id": batch_id, "batch_date": day.isoformat()}


def quick_history(payload: dict, reference_time_iso: str | None) -> dict:
    code = payload.get("building_stay_code", "unknown")
    if code not in BUILDING_STAY:
        raise ValueError("室内停留时长分档无效")
    label, interval = BUILDING_STAY[code]
    note = str(payload.get("special_note") or "").strip()
    return {
        "form_version": QUICK_FORM, "legacy_fields": "not_collected",
        "entered_time_iso": wall_iso(), "reference_time_iso": reference_time_iso,
        "values": {**dict.fromkeys((*HISTORY_OPTIONS, *DURATION_FIELDS)),
                   "building_stay": {"code": code, "label": label, "interval_minutes": interval},
                   "special_note": note or None},
    }


def environment_payload(payload: dict) -> dict:
    """校验表单值，允许部分温湿度；有效性由只读结算统一判定。"""
    measurement_id = str(payload.get("measurement_id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", measurement_id):
        raise ValueError("缺少本次环境录入编号")
    entered = aware_time(payload.get("entered_time_iso"))
    if entered is None or entered > aware_time(wall_iso()):
        raise ValueError("环境录入时刻无效")
    stamp = aware_time(payload.get("reading_time_iso"))
    if stamp is None or stamp > entered:
        raise ValueError("读表时刻应为当前或更早的带时区时间")
    result = {"measurement_id": measurement_id, "reading_time_iso": payload["reading_time_iso"],
              "entered_time_iso": payload["entered_time_iso"]}
    for key, (label, lower, upper) in ENV_FIELDS.items():
        raw = payload.get(key)
        value = finite(raw)
        if raw not in (None, "") and (value is None or not lower <= value <= upper):
            raise ValueError(f"{label}请输入 {lower}–{upper} 范围内的读数，或留空")
        result[key] = value
    result["instrument_note"] = str(payload.get("instrument_note") or "").strip() or None
    result["operator_note"] = str(payload.get("operator_note") or "").strip() or None
    return result


def valid_environment(row: dict) -> bool:
    stamp, entered = aware_time(row.get("reading_time_iso")), aware_time(row.get("entered_time_iso"))
    air, rh = finite(row.get("air_temp_c")), finite(row.get("rh_pct"))
    return (stamp is not None and entered is not None and stamp <= entered and air is not None
            and rh is not None and 0 <= rh <= 100 and bool(str(row.get("instrument_note") or "").strip()))
