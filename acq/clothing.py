"""本次着装清单、选择规范化与摘要。

着装属于**本次会话**，不是受试者永久属性。本模块只负责：

- 默认清单（覆盖冬季/夏季、可多层搭配，按贴身层/上衣/外套/下装/鞋/袜/其他分组）；
- 把界面传来的分组选择规范成可持久化快照：保存**编码、显示名称、清单版本**，
  并区分「未填写」与「明确无」；
- 生成人工可读摘要，供界面、frames.csv 和 keyframe meta 使用。

clo（服装热阻）留到后续按统一服装热阻表估算；采集阶段只保存原始着装记录，
本模块**不计算 clo**，也不把温度/季节推测成衣物。
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

CLOTHING_CATALOG_VERSION = "clothing-1"

#: 默认着装清单。``multi=True`` 表示可多层多选；``none`` 选项表示「明确无」，
#: 与「整组未填写」不同。鞋/袜为单选，避免互相矛盾的组合。
DEFAULT_CLOTHING_CATALOG: dict[str, Any] = {
    "version": CLOTHING_CATALOG_VERSION,
    "title": "本次着装（按实际穿在身上的衣物勾选）",
    "note": (
        "着装属于本次会话；允许真实多层搭配。未填写的组与明确选择「无」分开保存。"
        "clo 不在此计算，后续按统一服装热阻表估算。"
    ),
    "groups": [
        {
            "group": "base_layer",
            "title": "贴身层",
            "multi": True,
            "options": [
                {"code": "none", "label": "无（明确不穿）", "explicit_none": True},
                {"code": "underwear", "label": "普通内衣"},
                {"code": "thermal_top", "label": "保暖上衣"},
                {"code": "thermal_bottom", "label": "秋裤／保暖下装"},
            ],
        },
        {
            "group": "top",
            "title": "上衣",
            "multi": True,
            "options": [
                {"code": "none", "label": "无（明确不选）", "explicit_none": True},
                {"code": "tshirt", "label": "T恤／短袖针织衫"},
                {"code": "short_shirt", "label": "短袖衬衫"},
                {"code": "long_shirt", "label": "长袖衬衫"},
                {"code": "hoodie", "label": "卫衣"},
                {"code": "thin_sweater", "label": "薄毛衣"},
                {"code": "thick_sweater", "label": "厚毛衣"},
            ],
        },
        {
            "group": "outer",
            "title": "外套",
            "multi": True,
            "options": [
                {"code": "none", "label": "无外套", "explicit_none": True},
                {"code": "thin_coat", "label": "薄外套"},
                {"code": "thick_coat", "label": "厚外套／呢大衣"},
                {"code": "down_jacket", "label": "羽绒服"},
            ],
        },
        {
            "group": "bottom",
            "title": "下装",
            "multi": True,
            "options": [
                {"code": "none", "label": "无（明确不选）", "explicit_none": True},
                {"code": "shorts", "label": "短裤"},
                {"code": "thin_pants", "label": "薄长裤"},
                {"code": "thick_pants", "label": "厚长裤"},
                {"code": "thin_skirt", "label": "薄裙装"},
                {"code": "thick_skirt", "label": "厚裙装"},
            ],
        },
        {
            "group": "shoes",
            "title": "鞋",
            "multi": False,
            "options": [
                {"code": "none", "label": "无（赤脚）", "explicit_none": True},
                {"code": "normal", "label": "普通鞋"},
                {"code": "sandals", "label": "凉鞋"},
                {"code": "boots", "label": "靴子"},
            ],
        },
        {
            "group": "socks",
            "title": "袜子",
            "multi": False,
            "options": [
                {"code": "none", "label": "无袜", "explicit_none": True},
                {"code": "normal", "label": "普通袜"},
                {"code": "thick", "label": "厚保暖袜"},
            ],
        },
        {
            "group": "other",
            "title": "其他备注",
            "type": "text",
            "max_len": 200,
        },
    ],
}


def default_clothing_catalog() -> dict[str, Any]:
    """返回默认清单的深拷贝（调用方可以安全修改）。"""
    return json.loads(json.dumps(DEFAULT_CLOTHING_CATALOG, ensure_ascii=False))


def p1_clothing_catalog(base: dict[str, Any]) -> dict[str, Any]:
    """在原清单上增加快采专用编码，保留详细选项与原编码。"""
    catalog = deepcopy(base)
    catalog["version"] = f"{base['version']}+p1-quick-1"
    defaults = deepcopy(_group_map(DEFAULT_CLOTHING_CATALOG))
    groups = _group_map(catalog)
    additions = {
        "base_layer": [{"code": "no_thermal_layer", "label": "无保暖衣",
                        "excludes": ["thermal_top", "thermal_bottom"]}],
        "top": [{"code": "short_sleeve_unspecified", "label": "短袖（款式未分）",
                 "excludes": ["tshirt", "short_shirt"]}],
        "bottom": [{"code": "regular_pants", "label": "普通长裤"},
                   {"code": "skirt_unspecified", "label": "裙装（厚度未分）",
                    "excludes": ["thin_skirt", "thick_skirt"]}],
    }
    for gid in ("base_layer", "top", "outer", "bottom"):
        group = groups.get(gid)
        if group is None or group.get("type") == "text":
            if group is not None:
                catalog["groups"].remove(group)
            group = defaults[gid]
            catalog["groups"].append(group)
        group["multi"] = True
        known = {option["code"] for option in group["options"]}
        has_none = any(option.get("explicit_none") for option in group["options"])
        for option in defaults[gid]["options"]:
            if option["code"] not in known and not (option.get("explicit_none") and has_none):
                group["options"].append(option)
        # 若部署端自定义了「无」的编码，快捷区会读取该实际编码。
        extra = additions.get(gid, [])
        extra_codes = {item["code"] for item in extra}
        group["options"] = [item for item in group["options"] if item["code"] not in extra_codes] + extra
    return catalog


def clothing_conflicts(group: dict[str, Any], selected: str) -> set[str]:
    """返回指定衣物不能并存的编码，供快捷按钮、详细编辑与落盘共用。"""
    options = group.get("options", [])
    option = next((item for item in options if item["code"] == selected), {})
    if option.get("explicit_none"):
        return {item["code"] for item in options if item["code"] != selected}
    return set(option.get("excludes", [])) | {
        item["code"] for item in options if item.get("explicit_none") or selected in item.get("excludes", [])
    }


def validate_clothing_catalog(catalog: Any) -> list[str]:
    """校验清单结构；返回问题列表，空列表表示可用。"""
    problems: list[str] = []
    if not isinstance(catalog, dict):
        return ["clothing_catalog 必须是对象"]
    if not catalog.get("version"):
        problems.append("clothing_catalog 缺少 version")
    groups = catalog.get("groups")
    if not isinstance(groups, list) or not groups:
        return problems + ["clothing_catalog.groups 必须是非空列表"]
    seen_groups: set[str] = set()
    for index, group in enumerate(groups):
        if not isinstance(group, dict):
            problems.append(f"groups[{index}] 不是对象")
            continue
        gid = str(group.get("group") or "").strip()
        if not gid:
            problems.append(f"groups[{index}] 缺少 group")
            continue
        if gid in seen_groups:
            problems.append(f"着装分组重复: {gid}")
        seen_groups.add(gid)
        if group.get("type") == "text":
            continue
        options = group.get("options")
        if not isinstance(options, list) or not options:
            problems.append(f"{gid}.options 必须是非空列表")
            continue
        seen_codes: set[str] = set()
        none_count = 0
        for j, option in enumerate(options):
            if not isinstance(option, dict):
                problems.append(f"{gid}.options[{j}] 不是对象")
                continue
            code = str(option.get("code") or "").strip()
            if not code:
                problems.append(f"{gid}.options[{j}] 缺少 code")
                continue
            if code in seen_codes:
                problems.append(f"{gid} 编码重复: {code}")
            seen_codes.add(code)
            if not option.get("label"):
                problems.append(f"{gid}.options[{j}] 缺少 label")
            if option.get("explicit_none"):
                none_count += 1
        if none_count > 1:
            problems.append(f"{gid} 只能有一个 explicit_none 选项")
    return problems


def _group_map(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(group.get("group")): group
        for group in catalog.get("groups", [])
        if isinstance(group, dict) and group.get("group")
    }


def empty_clothing_groups(catalog: dict[str, Any]) -> dict[str, list[str]]:
    """所有分组均未填写（用于「清空/新会话」）。"""
    return {gid: [] for gid in _group_map(catalog)}


def _canonical_groups(value: Any) -> dict[str, list[str]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("clothing groups 必须是 {组: [编码...]} 对象")
    out: dict[str, list[str]] = {}
    for gid, codes in value.items():
        if codes is None:
            out[str(gid)] = []
        elif isinstance(codes, str):
            out[str(gid)] = [codes] if codes.strip() else []
        elif isinstance(codes, (list, tuple, set)):
            out[str(gid)] = [str(code).strip() for code in codes if str(code).strip()]
        else:
            raise ValueError(f"着装分组 {gid} 的选项必须是列表")
    return out


def normalize_clothing(
    catalog: dict[str, Any],
    groups: dict[str, Any] | None,
    *,
    other_note: str | None = None,
    catalog_version: str | None = None,
) -> dict[str, Any]:
    """把原始勾选规范化成可持久化快照（编码 + 显示名 + 状态 + 摘要）。

    规则：

    - 整组没有选择 = ``unfilled``（未填写），与 ``explicit_none``（明确无）不同；
    - 单选组最多一个编码；多选组可多个；
    - ``none`` 不能与其他编码同时出现（避免「无外套 + 羽绒服」这类矛盾）；
    - 未知分组/编码直接报错，不静默丢弃（防止界面版本不匹配时写错数据）。
    """
    problems = validate_clothing_catalog(catalog)
    if problems:
        raise ValueError("着装清单无效: " + "; ".join(problems))
    group_defs = _group_map(catalog)
    incoming = _canonical_groups(groups)
    unknown = sorted(set(incoming) - set(group_defs))
    if unknown:
        raise ValueError(f"未知着装分组: {', '.join(unknown)}")

    snapshot_groups: dict[str, dict[str, Any]] = {}
    summary_parts: list[str] = []
    missing: list[str] = []
    explicit_none: list[str] = []
    for gid, definition in group_defs.items():
        title = str(definition.get("title") or gid)
        codes = incoming.get(gid, [])
        if definition.get("type") == "text":
            text = str(other_note or "").strip()
            max_len = int(definition.get("max_len") or 200)
            if len(text) > max_len:
                raise ValueError(f"{title} 最多 {max_len} 个字符")
            state = "selected" if text else "unfilled"
            snapshot_groups[gid] = {
                "title": title,
                "state": state,
                "codes": [],
                "labels": [],
                "text": text,
            }
            if text:
                summary_parts.append(f"{title}：{text}")
            else:
                missing.append(gid)
            continue

        multi = bool(definition.get("multi"))
        options = {
            str(option.get("code")): option
            for option in definition.get("options", [])
            if isinstance(option, dict) and option.get("code")
        }
        if not multi and len(codes) > 1:
            raise ValueError(f"{title} 是单选组，不能同时选择: {', '.join(codes)}")
        seen: list[str] = []
        labels: list[str] = []
        none_codes: list[str] = []
        for code in codes:
            if code in seen:
                continue
            option = options.get(code)
            if option is None:
                raise ValueError(f"{title} 没有编码 {code!r}")
            seen.append(code)
            labels.append(str(option.get("label") or code))
            if option.get("explicit_none"):
                none_codes.append(code)
        if none_codes and len(seen) > 1:
            raise ValueError(f"{title} 选择了「无」就不能同时选择其他衣物")
        if any(set(seen) & clothing_conflicts(definition, code) for code in seen):
            raise ValueError(f"{title} 包含互相冲突的选项")
        if not seen:
            state = "unfilled"
            missing.append(gid)
        elif none_codes:
            state = "explicit_none"
            explicit_none.append(gid)
        else:
            state = "selected"
        snapshot_groups[gid] = {
            "title": title,
            "state": state,
            "codes": seen,
            "labels": labels,
            "text": "",
        }
        if state == "selected":
            summary_parts.append(f"{title}：{'、'.join(labels)}")
        elif state == "explicit_none":
            summary_parts.append(f"{title}：无")

    version = str(catalog_version or catalog.get("version") or CLOTHING_CATALOG_VERSION)
    summary = "；".join(summary_parts) if summary_parts else "未填写"
    payload = {
        "catalog_version": version,
        "groups": snapshot_groups,
        "other_note": str(other_note or "").strip() or None,
        "summary": summary,
        "missing_groups": missing,
        "explicit_none_groups": explicit_none,
    }
    payload["fingerprint"] = clothing_fingerprint(payload)
    return payload


def clothing_fingerprint(snapshot: dict[str, Any]) -> str:
    """对「清单版本 + 分组编码 + 备注」做稳定哈希，用于去重与追溯。"""
    payload = {
        "catalog_version": snapshot.get("catalog_version"),
        "groups": {
            gid: list((entry or {}).get("codes") or [])
            for gid, entry in (snapshot.get("groups") or {}).items()
        },
        "other_note": snapshot.get("other_note") or "",
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clothing_codes(snapshot: dict[str, Any] | None) -> dict[str, list[str]]:
    if not isinstance(snapshot, dict):
        return {}
    return {
        gid: list((entry or {}).get("codes") or [])
        for gid, entry in (snapshot.get("groups") or {}).items()
    }


def empty_clothing_snapshot(catalog: dict[str, Any]) -> dict[str, Any]:
    """未填写着装（新会话/无受试者时的显式空记录）。"""
    return normalize_clothing(catalog, {}, other_note=None)


def is_unfilled(snapshot: dict[str, Any] | None) -> bool:
    if not isinstance(snapshot, dict):
        return True
    return all(
        (entry or {}).get("state", "unfilled") == "unfilled"
        for entry in (snapshot.get("groups") or {}).values()
    ) and not (snapshot.get("other_note") or "")


__all__ = [
    "CLOTHING_CATALOG_VERSION",
    "DEFAULT_CLOTHING_CATALOG",
    "default_clothing_catalog",
    "validate_clothing_catalog",
    "normalize_clothing",
    "clothing_fingerprint",
    "clothing_codes",
    "empty_clothing_groups",
    "empty_clothing_snapshot",
    "is_unfilled",
]
