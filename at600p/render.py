"""温度数据 -> RGB 图渲染。"""

from __future__ import annotations

from array import array
from typing import Any

from .palette import get_palette


def auto_range(temps, low_pct: float = 0.0, high_pct: float = 1.0) -> tuple[float, float]:
    """按分位数取显示温宽，默认取 min/max。"""
    if low_pct <= 0.0 and high_pct >= 1.0:
        return min(temps), max(temps)
    data = sorted(temps)
    n = len(data)
    lo = data[max(0, min(n - 1, int(low_pct * (n - 1))))]
    hi = data[max(0, min(n - 1, int(high_pct * (n - 1))))]
    return lo, hi


def render_temps(
    temps,
    width: int,
    height: int,
    palette: str = "iron",
    tmin: float | None = None,
    tmax: float | None = None,
    low_pct: float = 0.0,
    high_pct: float = 1.0,
) -> bytes:
    """把温度列表渲染成 width*height*3 的 RGB 字节串。"""
    if tmin is None or tmax is None:
        a, b = auto_range(temps, low_pct, high_pct)
        tmin = a if tmin is None else tmin
        tmax = b if tmax is None else tmax
    if tmax <= tmin:
        tmax = tmin + 1e-6
    lut = get_palette(palette)
    span = tmax - tmin
    out = bytearray(width * height * 3)
    o = 0
    for v in temps:
        idx = int((v - tmin) / span * 255.0)
        if idx < 0:
            idx = 0
        elif idx > 255:
            idx = 255
        r, g, b = lut[idx]
        out[o] = r
        out[o + 1] = g
        out[o + 2] = b
        o += 3
    return bytes(out)


def render_rgb(
    frame: Any,
    palette: str = "gray",
    tmin: float | None = None,
    tmax: float | None = None,
    temps: array | None = None,
    low_pct: float = 0.0,
    high_pct: float = 1.0,
) -> bytes:
    """把温度数组渲染成 width*height*3 的 RGB 字节串。"""
    t = temps if temps is not None else frame.temps_c()
    return render_temps(t, frame.width, frame.height, palette=palette,
                        tmin=tmin, tmax=tmax, low_pct=low_pct, high_pct=high_pct)
