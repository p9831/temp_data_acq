"""P1 服装分项估算，依据 ASHRAE 55-2010 Addendum h，附录 B 方法 3。"""

from __future__ import annotations

VERSION = "p1-clo-ashrae55-2010h-v1"
SOURCE = ("https://www.ashrae.org/file%20library/technical%20resources/standards%20and%20guidelines/"
          "standards%20addenda/55_2010_h_final.pdf")
GARMENTS = {
    "base_layer": {"underwear": (.03, "普通内裤代理"), "thermal_top": (.20, "长袖保暖内衣"),
                   "thermal_bottom": (.15, "保暖内裤长款"), "no_thermal_layer": (0, "明确无保暖层")},
    "top": {"tshirt": (.08, "T 恤"), "short_sleeve_unspecified": (.17, "针织运动短袖代理"),
            "short_shirt": (.19, "短袖衬衫"), "long_shirt": (.25, "长袖衬衫"),
            "hoodie": (.34, "长袖运动衫代理"), "thin_sweater": (.25, "薄长袖毛衣"),
            "thick_sweater": (.36, "厚长袖毛衣")},
    "outer": {"thin_coat": (.36, "薄单排扣夹克代理"), "thick_coat": (.44, "厚单排扣夹克代理")},
    "bottom": {"shorts": (.08, "休闲短裤"), "thin_pants": (.15, "薄直筒裤"),
               "regular_pants": (.15, "薄直筒裤代理"), "thick_pants": (.24, "厚直筒裤"),
               "thin_skirt": (.14, "薄及膝裙"), "thick_skirt": (.23, "厚及膝裙")},
    "shoes": {"normal": (.02, "普通鞋"), "boots": (.10, "靴"), "sandals": (.02, "凉鞋")},
    "socks": {"normal": (.03, "中筒袜代理"), "thick": (.06, "厚及膝袜代理")},
}


def estimate(clothing: dict) -> dict:
    parts, unknown = [], []
    groups = clothing.get("groups", {})
    for group, reference in GARMENTS.items():
        selected = groups.get(group, {})
        codes = selected.get("codes", [])
        if selected.get("state") == "explicit_none":
            parts.append({"group": group, "code": codes[0], "reference_garment": "明确未穿", "clo": 0})
            continue
        if not codes or (group == "base_layer" and codes == ["no_thermal_layer"]):
            unknown.append(group)
        for code in codes:
            if code in reference:
                value, label = reference[code]
                parts.append({"group": group, "code": code, "reference_garment": label, "clo": value})
            else:
                unknown.append(f"{group}/{code}")
    if clothing.get("other_note"):
        unknown.append("other")
    subtotal = round(sum(item["clo"] for item in parts), 2)
    if subtotal > 1.5:
        unknown.append("outside_reference_range")
    return {"version": VERSION, "source": SOURCE, "reference_table": "B2-5.2.2.2B, Method 3",
            "method": "sum_of_garment_insulation", "clo": None if unknown else subtotal,
            "known_subtotal_clo": subtotal if parts else None, "components": parts, "unknown": unknown}
