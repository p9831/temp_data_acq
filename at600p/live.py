"""逐像素测温数据：16bit AD 还原、标定质量评估、帧对象。"""

from __future__ import annotations

import itertools
import math
import time
from array import array
from dataclasses import dataclass, field

WIDTH = 640
HEIGHT = 512
PIXELS = WIDTH * HEIGHT

_calibration_versions = itertools.count(1)


class CalibrationError(RuntimeError):
    """标定失败或标定质量不满足要求。"""


class FrameError(RuntimeError):
    """温度帧不可用（标定失效、时间不匹配等）。"""


# ---------------------------------------------------------------- 基础数学
def fit_linear(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """最小二乘拟合 y = a*x + b。"""
    n = len(xs)
    if n < 2:
        raise ValueError("至少需要两个点才能拟合")
    sx = sum(xs)
    sy = sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys))
    den = n * sxx - sx * sx
    if den == 0:
        raise ValueError("AD 值全部相同，无法拟合")
    a = (n * sxy - sx * sy) / den
    b = (sy - a * sx) / n
    return a, b


def decode_ad(frame: bytes) -> array:
    """655360 字节（高字节平面 + 低字节平面）→ 640×512 的 16bit AD 数组。

    返回 array('H')；比纯 Python 循环快一个数量级（C 层切片 + byteswap）。
    """
    if len(frame) < 2 * PIXELS:
        raise ValueError(f"数据帧长度 {len(frame)}，需要 {2 * PIXELS}")
    high = frame[:PIXELS]
    low = frame[PIXELS:2 * PIXELS]
    interleaved = bytearray(2 * PIXELS)
    interleaved[0::2] = high
    interleaved[1::2] = low
    arr = array("H", bytes(interleaved))
    arr.byteswap()  # 小端机器上换成大端语义
    return arr


# ---------------------------------------------------------------- 标定
@dataclass
class Calibration:
    """AD → °C 的线性标定：T = a * AD + b。"""

    a: float
    b: float
    residual_mae: float = 0.0
    residual_max: float = 0.0
    n_points: int = 0
    ad_span: float = 0.0
    temp_span: float = 0.0
    fingerprint: dict | None = None
    timestamp: float = field(default_factory=time.time)
    version: int = field(default_factory=lambda: next(_calibration_versions))
    _lut: list[float] | None = field(default=None, repr=False)

    def to_dict(self) -> dict:
        return {
            "a": self.a,
            "b": self.b,
            "residual_mae": round(self.residual_mae, 4),
            "residual_max": round(self.residual_max, 4),
            "n_points": self.n_points,
            "ad_span": round(self.ad_span, 2),
            "temp_span": round(self.temp_span, 4),
            "fingerprint": self.fingerprint,
            "timestamp": self.timestamp,
            "version": self.version,
        }

    def build_lut(self) -> None:
        a, b = self.a, self.b
        self._lut = [a * v + b for v in range(65536)]

    def ad_to_temp(self, ad: int) -> float:
        if self._lut is None:
            self.build_lut()
        return self._lut[ad]

    def temps(self, ad) -> list[float]:
        if self._lut is None:
            self.build_lut()
        lut = self._lut
        return [lut[v] for v in ad]


# 标定质量门槛（针对 AT600P 0–50°C 量程；可按实测调整）
MIN_ANCHORS = 8
MIN_AD_SPAN = 30.0
MIN_TEMP_SPAN = 0.5
MIN_SLOPE = 1e-6
MAX_SLOPE = 0.2
MAX_RESIDUAL_MAE = 1.0
MAX_RESIDUAL_MAX = 2.5


def assess_calibration(cal: Calibration, *, min_anchors: int = MIN_ANCHORS,
                       min_ad_span: float = MIN_AD_SPAN, min_temp_span: float = MIN_TEMP_SPAN,
                       max_mae: float = MAX_RESIDUAL_MAE, max_max: float = MAX_RESIDUAL_MAX) -> list[str]:
    """返回不满足条件的理由列表；空列表表示通过。"""
    reasons: list[str] = []
    if not math.isfinite(cal.a) or not math.isfinite(cal.b):
        reasons.append("斜率/截距不是有限数值")
    if cal.n_points < min_anchors:
        reasons.append(f"锚点数量 {cal.n_points} < {min_anchors}")
    if cal.ad_span < min_ad_span:
        reasons.append(f"AD 跨度 {cal.ad_span:.1f} < {min_ad_span}")
    if cal.temp_span < min_temp_span:
        reasons.append(f"温度跨度 {cal.temp_span:.2f}°C < {min_temp_span}°C")
    if not (MIN_SLOPE <= cal.a <= MAX_SLOPE):
        reasons.append(f"斜率 {cal.a:.6g} 超出合理范围 [{MIN_SLOPE}, {MAX_SLOPE}]")
    if cal.residual_mae > max_mae:
        reasons.append(f"拟合 MAE {cal.residual_mae:.3f}°C > {max_mae}°C")
    if cal.residual_max > max_max:
        reasons.append(f"拟合最大残差 {cal.residual_max:.3f}°C > {max_max}°C")
    return reasons


def fit_calibration(ad_means: list[float], temps_c: list[float],
                    fingerprint: dict | None = None) -> Calibration:
    a, b = fit_linear(ad_means, temps_c)
    errs = [abs(a * x + b - t) for x, t in zip(ad_means, temps_c)]
    cal = Calibration(
        a=a,
        b=b,
        residual_mae=sum(errs) / len(errs),
        residual_max=max(errs),
        n_points=len(ad_means),
        ad_span=max(ad_means) - min(ad_means),
        temp_span=max(temps_c) - min(temps_c),
        fingerprint=fingerprint,
    )
    cal.build_lut()
    return cal


# ---------------------------------------------------------------- 帧对象
@dataclass
class ThermalFrame:
    ad: array
    calibration: Calibration
    rtp_ts: int = 0
    recv_ts: float = field(default_factory=time.monotonic)  # 接收单调时钟
    frame_id: int = 0
    width: int = WIDTH
    height: int = HEIGHT
    source: str = "rtsp"
    _temps: list[float] | None = field(default=None, repr=False)

    @property
    def temps(self) -> list[float]:
        if self._temps is None:
            self._temps = self.calibration.temps(self.ad)
        return self._temps

    def stats(self) -> dict[str, float]:
        t = self.temps
        return {
            "min": min(t),
            "max": max(t),
            "avg": sum(t) / len(t),
            "center": t[(self.height // 2) * self.width + self.width // 2],
        }

    def temp_at(self, x: int, y: int) -> float:
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise IndexError(f"像素坐标越界: ({x}, {y})，范围 0..{self.width - 1} × 0..{self.height - 1}")
        return self.temps[y * self.width + x]


# ---------------------------------------------------------------- 区域网格
def region_grid(rows: int = 4, cols: int = 4, width: int = WIDTH, height: int = HEIGHT):
    """返回 (rects, 每块行/列范围)。rect 为 (x1,y1,x2,y2) 像素坐标含端点。"""
    rects = []
    for j in range(rows):
        y1 = j * height // rows
        y2 = (j + 1) * height // rows - 1
        for i in range(cols):
            x1 = i * width // cols
            x2 = (i + 1) * width // cols - 1
            rects.append((x1, y1, x2, y2))
    return rects


def ad_region_mean(ad, rect: tuple[int, int, int, int], step: int = 1) -> float:
    """区域 AD 均值。默认逐像素统计，与相机区域温度保持同一统计量。"""
    x1, y1, x2, y2 = rect
    total = 0
    count = 0
    for y in range(y1, y2 + 1, step):
        base = y * WIDTH
        for x in range(x1, x2 + 1, step):
            total += ad[base + x]
            count += 1
    return total / count
