"""抓拍保存：CSV（TAS 报表格式）+ 无水印图片 + 元数据。

可靠性约定：
- 严格模式（默认）请求的每种格式都必须成功，否则抛 SaveError；
- 全部文件先写进临时 staging 目录，成功后**按“数据文件→清单 JSON 最后”的顺序提交**；
- 提交失败会回滚已发布的文件和已备份的旧样本，不留下半套/错配料；
- 默认拒绝覆盖同名样本；overwrite=True 时先备份旧文件，失败可完整恢复；
- 清单 JSON 包含 committed/complete、每个文件的大小和 sha256，读取方应只消费
  `committed=true` 的样本。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid

from .png import write_png_rgb

CSV_HEADER = "区域名称,最高温,平均温,最低温,发射率,大气透过率,反射温度,环境温度,距离"
_FORMATS = ("csv", "png", "jpg")
_IMAGE_FORMATS = ("png", "jpg")
_COMMIT_ORDER = ("csv", "png", "jpg", "json")


class SaveError(RuntimeError):
    """保存失败（缺图、编码失败、提交失败等）。"""


def write_report_csv(
    path: str,
    temps: list[float],
    width: int = 640,
    height: int = 512,
    region: str = "G",
    emissivity: float = 1.0,
    transmittance: float = 1.0,
    reflected_temp: float = 25.0,
    ambient_temp: float = 25.0,
    distance: float = 2.0,
) -> None:
    vmin = min(temps)
    vmax = max(temps)
    vavg = sum(temps) / len(temps)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        fh.write(CSV_HEADER + "\n")
        fh.write(
            f"{region},{vmax:.1f},{vavg:.1f},{vmin:.1f},"
            f"{emissivity:.2f},{transmittance:.2f},{reflected_temp:.1f},"
            f"{ambient_temp:.1f},{distance:.1f}\n\n"
        )
        fh.write("," + ",".join(str(x) for x in range(1, width + 1)) + ",\n")
        for y in range(height):
            row = temps[y * width:(y + 1) * width]
            fh.write(f"{y + 1}," + ",".join(f"{v:.1f}" for v in row) + ",\n")


def write_png(path: str, rgb: bytes, width: int = 640, height: int = 512) -> None:
    write_png_rgb(path, width, height, rgb)


def _encode_jpg_from_rgb(rgb: bytes, jpg_path: str, width: int, height: int,
                         ffmpeg: str | None = None, quality: int = 3) -> bool:
    """用 ffmpeg 直接把 RGB24 编码成 JPEG（不依赖是否请求了 PNG）。"""
    exe = ffmpeg
    if exe is None:
        from .video import find_ffmpeg
        try:
            exe = find_ffmpeg()
        except FileNotFoundError:
            return False
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-i", "pipe:0",
             "-q:v", str(quality), jpg_path],
            input=rgb, check=True, timeout=20,
        )
        return os.path.exists(jpg_path) and os.path.getsize(jpg_path) > 0
    except Exception:  # noqa: BLE001
        return False


def png_to_jpg(png_path: str, jpg_path: str, ffmpeg: str | None = None, quality: int = 3) -> bool:
    exe = ffmpeg
    if exe is None:
        from .video import find_ffmpeg
        try:
            exe = find_ffmpeg()
        except FileNotFoundError:
            return False
    try:
        subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-y", "-i", png_path,
             "-q:v", str(quality), jpg_path],
            check=True, timeout=20,
        )
        return os.path.exists(jpg_path) and os.path.getsize(jpg_path) > 0
    except Exception:  # noqa: BLE001
        return False


def default_stem(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    return time.strftime("%Y%m%d_%H%M%S", time.localtime(ts)) + f"_{int(ts * 1000) % 1000:03d}"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save_snapshot(
    out_dir: str,
    temps: list[float],
    rgb: bytes | None,
    calibration: dict | None = None,
    meta: dict | None = None,
    stem: str | None = None,
    width: int = 640,
    height: int = 512,
    fmt: tuple[str, ...] = ("csv", "png", "jpg"),
    emissivity: float = 1.0,
    transmittance: float = 1.0,
    reflected_temp: float = 25.0,
    ambient_temp: float = 25.0,
    distance: float = 2.0,
    ffmpeg: str | None = None,
    strict: bool = True,
    overwrite: bool = False,
) -> dict:
    """保存一次完整样本（整体提交）。

    返回 dict：各格式路径 + `complete`/`failed`/`committed`/`manifest`。
    strict=True 时任何失败都会抛 SaveError，且不会留下半套文件。
    """
    fmt = tuple(fmt)
    unknown = [f for f in fmt if f not in _FORMATS]
    if unknown:
        raise SaveError(f"未知输出格式: {unknown}")
    if not fmt:
        raise SaveError("至少需要一种输出格式")
    if rgb is None and any(f in _IMAGE_FORMATS for f in fmt):
        raise SaveError("请求了图片格式（png/jpg）但没有视频帧")

    os.makedirs(out_dir, exist_ok=True)
    stem = stem or default_stem()
    token = uuid.uuid4().hex[:12]
    staging = os.path.join(out_dir, f".staging-{token}")
    backup = os.path.join(out_dir, f".backup-{token}")
    os.makedirs(staging, exist_ok=False)

    staged: dict[str, str] = {}
    sizes: dict[str, int] = {}
    failed: list[str] = []

    def _stage(ext: str) -> str:
        return os.path.join(staging, f"{stem}.{ext}")

    try:
        try:
            if "csv" in fmt:
                path = _stage("csv")
                write_report_csv(
                    path, temps, width, height,
                    emissivity=emissivity, transmittance=transmittance,
                    reflected_temp=reflected_temp, ambient_temp=ambient_temp, distance=distance,
                )
                staged["csv"] = path
            if "png" in fmt:
                path = _stage("png")
                write_png(path, rgb, width, height)
                staged["png"] = path
            if "jpg" in fmt:
                path = _stage("jpg")
                source_png = staged.get("png")
                if source_png is not None:
                    ok = png_to_jpg(source_png, path, ffmpeg=ffmpeg)
                else:
                    # 未请求 PNG 也能独立编码 JPG
                    ok = _encode_jpg_from_rgb(rgb, path, width, height, ffmpeg=ffmpeg)
                if not ok:
                    raise SaveError("ffmpeg JPEG 编码失败")
                staged["jpg"] = path
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise SaveError(f"样本生成失败: {exc}") from exc
            # 非严格：记录失败的格式，继续尽量保存
            for ext in ("csv", "png", "jpg"):
                if ext in fmt and ext not in staged:
                    failed.append(ext)

        if strict and failed:
            raise SaveError(f"样本不完整，失败格式: {failed}")
        if not staged:
            raise SaveError("没有任何可保存的格式")

        for ext, path in staged.items():
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                raise SaveError(f"{ext} 文件为空")
            sizes[ext] = os.path.getsize(path)

        # 清单 JSON 最后提交；读取方只消费 committed=true 的样本
        manifest_path = _stage("json")
        info = {
            "stem": stem,
            "time": time.time(),
            "committed": False,          # 提交成功后用最终 JSON 覆盖
            "complete": not failed,
            "failed": failed,
            "format": list(staged.keys()),
            "files": {ext: {"size": sizes[ext], "sha256": _sha256(staged[ext])}
                      for ext in staged},
        }
        if calibration:
            info["calibration"] = calibration
        if meta:
            info.update(meta)
        info.update({
            "emissivity": emissivity,
            "transmittance": transmittance,
            "reflected_temp": reflected_temp,
            "ambient_temp": ambient_temp,
            "distance": distance,
        })
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
        staged["json"] = manifest_path
        sizes["json"] = os.path.getsize(manifest_path)

        # ---------- 提交：整样本顺序发布 + 失败回滚 ----------
        targets = {ext: os.path.join(out_dir, f"{stem}.{ext}") for ext in staged}
        existing = [t for t in targets.values() if os.path.exists(t)]
        if existing and not overwrite:
            raise SaveError(f"同名样本已存在，拒绝覆盖: {os.path.basename(existing[0])}（可用 overwrite=True）")
        if existing:
            os.makedirs(backup, exist_ok=False)
            for target in existing:
                os.replace(target, os.path.join(backup, os.path.basename(target)))

        committed: list[str] = []
        try:
            for ext in _COMMIT_ORDER:
                if ext not in staged:
                    continue
                os.replace(staged[ext], targets[ext])
                committed.append(targets[ext])
                # 发布后校验大小
                if os.path.getsize(targets[ext]) != sizes[ext]:
                    raise SaveError(f"{ext} 发布后大小不一致")
            # 提交成功：把清单里的 committed 标记改成 true
            final_manifest = targets["json"]
            with open(final_manifest, "r+", encoding="utf-8") as fh:
                data = json.load(fh)
                data["committed"] = True
                fh.seek(0)
                fh.truncate()
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except Exception as exc:  # noqa: BLE001
            for target in committed:
                try:
                    os.remove(target)
                except OSError:
                    pass
            if os.path.isdir(backup):
                for name in os.listdir(backup):
                    try:
                        os.replace(os.path.join(backup, name), os.path.join(out_dir, name))
                    except OSError:
                        pass
            raise SaveError(f"样本提交失败，已回滚: {exc}") from exc

        result = dict(targets)
        result["complete"] = not failed
        result["failed"] = failed
        result["committed"] = True
        result["manifest"] = targets["json"]
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if os.path.isdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
