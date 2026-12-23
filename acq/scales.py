"""TSV / TCV / TPV 量表定义（可配置，默认只是待核对的初始模板）。

需求明确：量表逐项定义尚未确认，因此程序不硬编码三分类，而是把「原始选项、
数值编码、文字含义、方向」保存在配置和 session 中；session 内变更量表会记录
新版本。默认模板如下（**未确认为正式实验量表**）：

- TSV：-3…+3 七级热感觉（很冷…很热）
- TPV：-1 更凉 / 0 不变 / +1 更暖
- TCV：0 舒适 … 4 难以忍受（数值越大越不舒适）

缺失答案必须显式标为未作答，不得默认取中性/舒适。
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

DEFAULT_SCALES: dict[str, Any] = {
    "version": "template-1",
    "status": "initial-template-unconfirmed",
    "note": (
        "初始模板，尚未由实验负责人逐项确认；正式采集前请在配置中核对/修改。"
        "程序会保存本定义的版本号、编码与方向，不会只保存 Cold/Neutral/Hot 三分类。"
    ),
    "TSV": {
        "name": "TSV",
        "title": "热感觉投票 (Thermal Sensation Vote)",
        "question": "此刻整体热感觉如何？",
        "direction": "higher_means_warmer",
        "direction_note": "数值越大表示越热",
        "options": [
            {"code": -3, "label": "很冷", "meaning": "cold"},
            {"code": -2, "label": "冷", "meaning": "cool"},
            {"code": -1, "label": "凉", "meaning": "slightly cool"},
            {"code": 0, "label": "中性", "meaning": "neutral"},
            {"code": 1, "label": "暖", "meaning": "slightly warm"},
            {"code": 2, "label": "热", "meaning": "warm"},
            {"code": 3, "label": "很热", "meaning": "hot"},
        ],
    },
    "TCV": {
        "name": "TCV",
        "title": "热舒适投票 (Thermal Comfort Vote)",
        "question": "此刻对热环境的舒适程度如何？",
        "direction": "higher_means_less_comfortable",
        "direction_note": "数值越大表示越不舒适",
        "options": [
            {"code": 0, "label": "舒适", "meaning": "comfortable"},
            {"code": 1, "label": "稍不舒适", "meaning": "slightly uncomfortable"},
            {"code": 2, "label": "不舒适", "meaning": "uncomfortable"},
            {"code": 3, "label": "很不舒适", "meaning": "very uncomfortable"},
            {"code": 4, "label": "难以忍受", "meaning": "intolerable"},
        ],
    },
    "TPV": {
        "name": "TPV",
        "title": "热偏好投票 (Thermal Preference Vote)",
        "question": "此刻希望环境如何变化？",
        "direction": "higher_means_warmer_preference",
        "direction_note": "数值越大表示更希望变暖",
        "options": [
            {"code": -1, "label": "更凉", "meaning": "prefer cooler"},
            {"code": 0, "label": "不变", "meaning": "no change"},
            {"code": 1, "label": "更暖", "meaning": "prefer warmer"},
        ],
    },
}

SCALE_KEYS = ("TSV", "TCV", "TPV")

WINTER_P1_SCALES = deepcopy(DEFAULT_SCALES)
WINTER_P1_SCALES.update(
    version="winter_p1_scale_v1",
    status="pilot-pending-field-verification",
    note="冬季 P1 先导量表。开站前请向研究负责人核对题干、编码与方向。",
)
for _key, _question in (
    ("TSV", "此刻，您全身的冷热感觉如何？"),
    ("TCV", "此刻，您对周围热环境的舒适程度如何？"),
    ("TPV", "此刻，您希望周围的温度怎样变化？"),
):
    WINTER_P1_SCALES[_key]["question"] = _question
for _option, _label in zip(
    WINTER_P1_SCALES["TSV"]["options"], ("冷", "凉", "微凉", "不冷不热", "微暖", "暖", "热")
):
    _option["label"] = _label


def _as_dict(scales: dict[str, Any] | str | None) -> dict[str, Any]:
    if scales is None:
        return json.loads(json.dumps(DEFAULT_SCALES))
    if isinstance(scales, dict):
        return scales
    if isinstance(scales, str):
        with open(scales, "r", encoding="utf-8") as fh:
            return json.load(fh)
    raise TypeError("scales 必须是 dict 或 JSON 路径")


def validate_scale_set(scales: dict[str, Any] | str | None) -> list[str]:
    """返回量表定义的问题列表；空列表表示可用。"""
    try:
        data = _as_dict(scales)
    except Exception as exc:  # noqa: BLE001
        return [f"无法读取量表定义: {exc}"]
    problems: list[str] = []
    if not data.get("version"):
        problems.append("量表缺少 version")
    for key in SCALE_KEYS:
        entry = data.get(key)
        if not isinstance(entry, dict):
            problems.append(f"缺少 {key} 定义")
            continue
        options = entry.get("options")
        if not isinstance(options, list) or len(options) < 2:
            problems.append(f"{key}.options 至少要两个选项")
            continue
        codes: set[Any] = set()
        for i, opt in enumerate(options):
            if not isinstance(opt, dict):
                problems.append(f"{key}.options[{i}] 不是对象")
                continue
            code = opt.get("code")
            if code is None:
                problems.append(f"{key}.options[{i}] 缺少 code")
            elif code in codes:
                problems.append(f"{key} 编码重复: {code}")
            else:
                codes.add(code)
            if not opt.get("label"):
                problems.append(f"{key}.options[{i}] 缺少 label")
        if not entry.get("direction"):
            problems.append(f"{key} 缺少 direction")
    return problems


def scale_set(scales: dict[str, Any] | str | None = None) -> dict[str, Any]:
    data = _as_dict(scales)
    problems = validate_scale_set(data)
    if problems:
        raise ValueError("量表定义无效: " + "; ".join(problems))
    return data


def options_for(scales: dict[str, Any] | str, key: str) -> list[dict[str, Any]]:
    data = _as_dict(scales)
    return list(data[key]["options"])


def option_by_code(scales: dict[str, Any] | str, key: str, code: Any) -> dict[str, Any] | None:
    for option in options_for(scales, key):
        if option.get("code") == code:
            return option
    return None


def scale_fingerprint(scales: dict[str, Any] | str) -> str:
    data = _as_dict(scales)
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def describe(scales: dict[str, Any] | str | None = None) -> str:
    data = _as_dict(scales)
    lines = [
        f"量表版本: {data.get('version')}（{data.get('status', 'unknown')}）",
        f"说明: {data.get('note', '')}",
    ]
    for key in SCALE_KEYS:
        entry = data.get(key, {})
        labels = " / ".join(
            f"{opt.get('label')}({opt.get('code')})" for opt in entry.get("options", [])
        )
        lines.append(f"{key} - {entry.get('title', '')}：{labels}；方向：{entry.get('direction')}")
    return "\n".join(lines)
