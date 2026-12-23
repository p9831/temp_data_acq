"""伪彩调色板。

TAS 内置的 palette 名称（从 TAS.exe 字符串提取）：Iron / Rainbow / Rainbow HC /
gpGrayscale 等。P0 先提供灰度 + 常用近似实现；TAS 精确调色板后续从
TAS 资源（:/res/outPalettePad.dat）或 "温度-颜色" 样本对反推后替换。
"""

from __future__ import annotations

LUT_SIZE = 256


def _interp(stops: list[tuple[float, tuple[int, int, int]]]) -> list[tuple[int, int, int]]:
    """按 0..1 位置锚点线性插值出 256 级 LUT。"""
    out: list[tuple[int, int, int]] = []
    for i in range(LUT_SIZE):
        x = i / (LUT_SIZE - 1)
        for j in range(len(stops) - 1):
            x0, c0 = stops[j]
            x1, c1 = stops[j + 1]
            if x0 <= x <= x1:
                t = 0.0 if x1 == x0 else (x - x0) / (x1 - x0)
                out.append(tuple(round(c0[k] + (c1[k] - c0[k]) * t) for k in range(3)))
                break
        else:
            out.append(stops[-1][1])
    return out


_STOPS = {
    # 灰度：黑->白
    "gray": [(0.0, (0, 0, 0)), (1.0, (255, 255, 255))],
    "white_hot": [(0.0, (0, 0, 0)), (1.0, (255, 255, 255))],
    "black_hot": [(0.0, (255, 255, 255)), (1.0, (0, 0, 0))],
    # 铁红（近似 FLIR Ironbow）
    "iron": [
        (0.00, (0, 0, 0)),
        (0.10, (0, 0, 70)),
        (0.25, (60, 0, 120)),
        (0.40, (150, 0, 130)),
        (0.55, (220, 20, 60)),
        (0.70, (255, 90, 0)),
        (0.82, (255, 180, 0)),
        (0.92, (255, 255, 80)),
        (1.00, (255, 255, 255)),
    ],
    # 彩虹
    "rainbow": [
        (0.00, (0, 0, 120)),
        (0.20, (0, 0, 255)),
        (0.40, (0, 255, 255)),
        (0.60, (0, 255, 0)),
        (0.80, (255, 255, 0)),
        (1.00, (255, 0, 0)),
    ],
    # 高对比彩虹
    "rainbow_hc": [
        (0.00, (0, 0, 255)),
        (0.25, (0, 255, 255)),
        (0.50, (0, 255, 0)),
        (0.75, (255, 255, 0)),
        (1.00, (255, 0, 0)),
    ],
}

PALETTES: dict[str, list[tuple[int, int, int]]] = {name: _interp(stops) for name, stops in _STOPS.items()}


def get_palette(name: str = "gray") -> list[tuple[int, int, int]]:
    try:
        return PALETTES[name]
    except KeyError:
        raise ValueError(f"未知 palette {name!r}，可选 {sorted(PALETTES)}") from None


def names() -> list[str]:
    return sorted(PALETTES)
