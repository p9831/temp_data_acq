"""冬季 P1 v2 快门、到访凭据及平铺数据目录。"""

from __future__ import annotations

import copy
import csv
import math
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import numpy as np

from at600p.png import write_png_gray

from . import p1, p1_clo
from .clothing import normalize_clothing, p1_clothing_catalog
from .export import export_tiff
from .models import SubjectProfile
from .scales import SCALE_KEYS, WINTER_P1_SCALES, option_by_code
from .util import atomic_write_json, free_disk_bytes, fsync_dir, read_json, sha256_file, wall_iso, write_csv_atomic

VERSION = "winter_p1_v2"
WORKFLOW_VERSION = "ordered-1"
POSES = {"front": "正面", "left": "左转", "right": "右转"}
PROFILE_LABELS = {"age": "年龄", "sex": "性别", "height_cm": "身高", "weight_kg": "体重"}
SHARING = {"project_only": "仅本课题使用", "request": "允许其他研究者申请使用",
           "public": "允许公开下载", "undecided": "未询问或未决定"}
CSV_FIELDS = (
    "image_id", "subject_id", "visit_id", "vote_id", "tiff_path", "png_path", "source_time_iso",
    "pose", "burst_id", "burst_seq", "location", "distance_m", "tsv", "tcv", "tpv", "scale_version",
    "vote_time_iso", "delta_s", "air_temp_c", "rh_pct", "globe_temp_c", "wind_speed_ms", "clo",
    "age", "sex", "height_cm", "weight_kg", "bmi", "building_stay", "sharing_scope",
)
VISIT_PATTERN = re.compile(r"([A-Z][A-Z0-9-]{1,19})_V(\d{2,})")


def missing_poses(doc: dict) -> list[str]:
    saved = {image["pose"] for image in doc["images"] if image["status"] == "saved"}
    return [label for pose, label in POSES.items() if pose not in saved]


def visits(root: Path) -> list[dict]:
    rows = []
    for path in sorted(root.glob("*/visit.json")):
        if VISIT_PATTERN.fullmatch(path.parent.name):
            row = read_json(str(path))
            if isinstance(row, dict) and row.get("protocol_version") == VERSION and row.get("visit_id") == path.parent.name:
                rows.append(row)
    return rows


def _save_npz(path: Path, image_id: str, ad: np.ndarray) -> None:
    entries = {}
    if path.exists():
        with np.load(path, allow_pickle=False) as source:
            entries = {key: source[key] for key in source.files}
    entries[image_id] = ad
    fd, tmp = tempfile.mkstemp(prefix=".ad-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            np.savez(output, **entries)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
        fsync_dir(str(path.parent))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class ShutterVisit:
    """较短到访的单写者。visit.json 是来源记录，根 CSV 是可重复更新的投影。"""

    def __init__(self, root: Path, catalog: dict, mock: bool):
        self.root = root
        self.catalog = p1_clothing_catalog(catalog)
        self.mock = mock
        self.setup = None
        self.doc = None

    def _environment(self, raw: dict | None, station: dict) -> dict | None:
        if raw is None:
            return None
        env = p1.environment_payload(raw)
        ref = raw.get("origin")
        if ref:
            original = next((row for row in visits(self.root) if row["visit_id"] == ref["session_id"]), None)
            source = (original or {}).get("environment") or {}
            if (not original or original.get("status") != "completed"
                    or original.get("mock") != self.mock or original["station"]["batch_id"] != station["batch_id"]
                    or source.get("origin") or source.get("reading_time_iso") != env["reading_time_iso"]
                    or source.get("measurement_id") != ref["reading_id"] or not p1.valid_environment(source)):
                raise ValueError("同批原始实测不可用，请重新测量")
            env.update({key: source.get(key) for key in (*p1.ENV_FIELDS, "instrument_note")})
            env["origin"] = {"visit_id": original["visit_id"], "measurement_id": source["measurement_id"],
                             "reading_time_iso": source["reading_time_iso"],
                             "entered_time_iso": source["entered_time_iso"]}
        return env

    def latest_environment(self, location: str, distance: str) -> dict | None:
        station = self.doc["station"] if self.doc else p1.capture_setup(location, distance, self.setup)
        if self.doc is None:
            self.setup = station
        candidates = []
        for visit in visits(self.root):
            env = visit.get("environment")
            if (visit["station"]["batch_id"] == station["batch_id"] and visit["mock"] == self.mock
                    and visit.get("status") == "completed" and env and not env.get("origin")
                    and p1.valid_environment(env)):
                candidates.append({**env, "session_id": visit["visit_id"], "reading_id": env["measurement_id"]})
        return max(candidates, key=lambda item: p1.aware_time(item["reading_time_iso"]), default=None)

    def _details(self, identity: str, station: dict, details: dict) -> dict:
        profile = SubjectProfile.from_dict(details["profile"], subject_id=identity)
        if errors := profile.validate():
            raise ValueError("、".join(errors))
        declared = details.get("profile_missing", ())
        missing = [key for key in PROFILE_LABELS if getattr(profile, key) is None]
        if unfilled := [PROFILE_LABELS[key] for key in missing if key not in declared]:
            raise ValueError(f"请填写{'、'.join(unfilled)}，或明确记为「缺答」")
        raw = details["clothing"]
        clothing = normalize_clothing(self.catalog, raw["groups"], other_note=raw["other_note"])
        history = p1.quick_history(details["history"], None)["values"]
        return {"profile": profile.snapshot(), "profile_missing": missing,
                "clothing": clothing, "clo_estimate": p1_clo.estimate(clothing),
                "building_stay": history["building_stay"], "note": history["special_note"],
                "environment": self._environment(details.get("environment"), station)}

    def next_subject(self) -> str:
        used = {row["subject_id"] for row in visits(self.root)}
        n = 1
        while f"P{n:03d}" in used:
            n += 1
        return f"P{n:03d}"

    def begin(self, subject: str, location: str, distance: str, operator: str, approved: bool,
              scope: str, details: dict, camera: dict) -> dict:
        if self.doc is not None:
            raise ValueError("请先完成本次到访")
        subject = subject.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9-]{1,19}", subject):
            raise ValueError("请输入匿名编号，例如 P001")
        if not operator.strip():
            raise ValueError("请填写操作员")
        if not approved:
            raise ValueError("请确认受试者已签署纸质知情同意书")
        if scope not in SHARING:
            raise ValueError("共享范围无效")
        self.setup = p1.capture_setup(location, distance, self.setup)
        station = {**self.setup, "operator": operator.strip()}
        extra = self._details(subject, station, details)
        consent = {"participation": True, "sharing_scope": scope, "sharing_label": SHARING[scope],
                   "recorded_time_iso": wall_iso()}
        return self._open_visit(subject, station, consent, extra, camera)

    def _open_visit(self, subject: str, station: dict, consent: dict, extra: dict, camera: dict,
                    *, retake_of: str | None = None) -> dict:
        previous = self.doc
        self.root.mkdir(parents=True, exist_ok=True)
        existing = [int(match[2]) for path in self.root.glob(f"{subject}_V*")
                    if (match := VISIT_PATTERN.fullmatch(path.name))]
        number = max(existing, default=0) + 1
        if retake_of is None and number > 1:
            prior_id = f"{subject}_V{number - 1:02}"
            prior = read_json(str(self.root / prior_id / "visit.json"), default={})
            if isinstance(prior, dict) and prior.get("status") == "voided" and prior.get("mock") == self.mock:
                retake_of = prior_id
        visit_id = f"{subject}_V{number:02}"
        path = self.root / visit_id
        path.mkdir()
        now = wall_iso()
        self.doc = {
            "schema_version": 1, "protocol_version": VERSION, "workflow_version": WORKFLOW_VERSION, "mock": self.mock,
            "visit_id": visit_id, "subject_id": subject, "visit_number": number,
            "retake_of_visit_id": retake_of,
            "status": "active", "start_time_iso": now, "start_monotonic": time.monotonic(),
            "clock_run_id": uuid.uuid4().hex, "end_time_iso": None,
            "station": station, "consent": consent,
            "temperature": {"unit": "degC", "dtype": "float32", "formula": "float32(AD)*float32(a)+float32(b)",
                            "time_basis": "temperature_source_receive", "exposure_time_available": False},
            "preview": {"format": "gray8", "lower_degC": 20, "upper_degC": 40,
                        "mapping": "round(clip((T-20)/20,0,1)*255)", "source": "same_temperature_matrix"},
            "camera_at_start": camera, "camera_configs": {}, "calibrations": {},
            "scale": copy.deepcopy(WINTER_P1_SCALES), "vote_revisions": [], "vote_anchor": None,
            "details_saved_time_iso": now,
            "bursts": [], "images": [], **extra,
        }
        try:
            self._write()
        except Exception:
            self.doc = previous
            path.rmdir()
            raise
        return self.doc

    def void_and_restart(self, read_camera_config) -> dict:
        previous = self.doc
        if not previous or previous["status"] not in ("active", "voided"):
            raise ValueError("只有正在采集或已作废待重采的到访可以开始重采")
        if previous["status"] == "active":
            self.doc = {**previous, "status": "voided", "void_reason": "operator_retake",
                        "end_time_iso": wall_iso(), "end_monotonic": time.monotonic()}
            try:
                self._write()
            except OSError:
                self.doc = previous
                raise
        extra = copy.deepcopy({key: previous[key] for key in
                               ("profile", "profile_missing", "clothing", "clo_estimate",
                                "building_stay", "note", "environment")})
        camera = read_camera_config().to_dict()
        return self._open_visit(previous["subject_id"], copy.deepcopy(previous["station"]),
                                copy.deepcopy(previous["consent"]), extra, camera,
                                retake_of=previous["visit_id"])

    @property
    def directory(self) -> Path:
        return self.root / self.doc["visit_id"]

    def _write(self) -> None:
        atomic_write_json(str(self.directory / "visit.json"), self.doc)

    def submit(self, codes: dict, stamp: tuple[float, str], *, correction: bool = False) -> dict:
        doc = self.doc
        if not doc or doc["status"] != "active":
            raise ValueError("请先登记本位再提交问卷")
        revisions = doc["vote_revisions"]
        if bool(revisions) != correction:
            raise ValueError("已提交时请使用「更正本轮」")
        answers = {}
        for key in SCALE_KEYS:
            code = codes[key]
            option = None if code is None else option_by_code(WINTER_P1_SCALES, key, code)
            if code is not None and option is None:
                raise ValueError(f"{key} 编码无效")
            answers[key] = {"code": code, "label": option["label"] if option else None, "missing": code is None}
        vote = {"vote_id": f"{doc['visit_id']}_Q01", "version": len(revisions) + 1,
                "correction_of_version": len(revisions) or None, "submitted_monotonic": stamp[0],
                "submitted_time_iso": stamp[1], "answers": answers}
        old_anchor = doc["vote_anchor"]
        if old_anchor is None and codes["TSV"] is not None:
            doc["vote_anchor"] = {"monotonic": stamp[0], "time_iso": stamp[1], "version": vote["version"]}
        revisions.append(vote)
        try:
            self._write()
        except OSError:
            revisions.pop()
            doc["vote_anchor"] = old_anchor
            raise
        return vote

    def save_details(self, details: dict) -> None:
        if self.doc["status"] != "active":
            raise ValueError("当前到访正在收尾")
        updates = self._details(self.doc["subject_id"], self.doc["station"], details)
        old = self.doc
        self.doc = {**old, **updates, "details_saved_time_iso": wall_iso()}
        try:
            self._write()
        except OSError:
            self.doc = old
            raise

    def capture(self, pose: str, count: int, stamp: tuple[float, str], controller) -> dict:
        doc = self.doc
        if not doc or doc["status"] != "active" or pose not in POSES or count not in (1, 3):
            raise ValueError("到访状态、姿态或拍摄张数无效")
        if not doc["vote_revisions"]:
            raise ValueError("请先提交本轮问卷，再拍摄三种姿态")
        burst_id = f"B{len(doc['bursts']) + 1:02}"
        prior = next((item["burst_id"] for item in reversed(doc["bursts"]) if item["pose"] == pose), None)
        burst = {"burst_id": burst_id, "pose": pose, "trigger_monotonic": stamp[0],
                 "trigger_time_iso": stamp[1], "requested": count, "images": [], "failures": [],
                 "repeat_pose": prior is not None, "repeat_of_burst_id": prior}
        doc["bursts"].append(burst)
        try:
            self._write()
        except OSError:
            doc["bursts"].pop()
            raise
        after = stamp[0]
        try:
            free = free_disk_bytes(str(self.root))
            if free is not None and free < controller.config.storage.disk_stop_gb * 1024 ** 3:
                raise OSError("磁盘剩余空间低于停止阈值")
            config = controller.p1_shutter_config()
        except Exception as exc:
            burst["failures"].append({"burst_seq": 1, "reason": str(exc)})
        else:
            seen = {tuple(image["source_key"]) for image in doc["images"]}
            connection = None
            for sequence in range(1, count + 1):
                try:
                    frame, pairing = controller.p1_shutter_frame(after, config)
                    after = math.nextafter(frame.recv_monotonic, math.inf)
                    if frame.key() in seen or (connection is not None and connection != frame.connection_id):
                        raise ValueError("源帧重复或连拍中连接改变")
                    seen.add(frame.key())
                    connection = frame.connection_id
                    image = self._save_frame(burst, sequence, frame, config, pairing)
                    if image["image_id"] not in burst["images"]:
                        burst["images"].append(image["image_id"])
                except Exception as exc:
                    burst["failures"].append({"burst_seq": sequence, "reason": str(exc)})
                    break
        if len(burst["images"]) != count:
            burst["not_saved"] = count - len(burst["images"])
        self._write()
        return burst

    def _save_frame(self, burst: dict, sequence: int, frame, config, pairing: dict) -> dict:
        doc = self.doc
        if frame.ad.shape != (frame.height, frame.width) or frame.ad.dtype != np.uint16:
            raise ValueError("原始 AD 形状或类型无效")
        calibration = frame.calibration.to_dict()
        configs = doc["camera_configs"]
        wire_config = config.to_dict()
        config_id = next((key for key, snap in configs.items() if snap == wire_config), None)
        if config_id is None:
            config_id = f"C{len(configs) + 1:03}"
            configs[config_id] = wire_config
        cal_id = f"{frame.connection_id}-K{frame.calibration.version:03}"
        doc["calibrations"][cal_id] = calibration
        dt = p1.aware_time(frame.recv_wall_iso)
        if dt is None:
            raise ValueError("源帧缺少带时区接收时间")
        name_time = dt.strftime("%Y%m%d_%H%M%S_") + f"{dt.microsecond // 1000:03}"
        image_id = f"{doc['visit_id']}_{name_time}_{burst['pose']}_{burst['burst_id']}_{sequence:02}"
        image = {"image_id": image_id, "pose": burst["pose"], "burst_id": burst["burst_id"],
                 "burst_seq": sequence, "source_key": list(frame.key()), "source_time_iso": frame.recv_wall_iso,
                 "source_recv_monotonic": frame.recv_monotonic, "source": frame.source,
                 "width": frame.width, "height": frame.height, "camera_config_id": config_id,
                 "calibration_id": cal_id, "live_video_pair_check": pairing, "warnings": list(frame.warnings),
                 "tiff_path": f"{image_id}.tiff", "png_path": f"{image_id}.png", "status": "writing"}
        tiff = self.directory / image["tiff_path"]
        png = self.directory / image["png_path"]
        if tiff.exists() or png.exists():
            raise FileExistsError("照片文件名已存在")
        temps = frame.temps_f32()
        if not np.all(np.isfinite(temps)):
            raise ValueError("标定后的温度矩阵包含无效值")
        gray = np.rint(np.clip((temps - 20) / 20, 0, 1) * 255).astype(np.uint8)
        doc["images"].append(image)
        self._write()
        temp_png = png.with_suffix(".png.part")
        try:
            export_tiff(temps, str(tiff))
            write_png_gray(str(temp_png), frame.width, frame.height, gray.tobytes())
            with temp_png.open("r+b") as stream:
                os.fsync(stream.fileno())
            os.replace(temp_png, png)
            _save_npz(self.directory / "raw_ad.npz", image_id, frame.ad)
            image.update(status="saved", sha256={"tiff": sha256_file(str(tiff)), "png": sha256_file(str(png))})
            self._write()
        except Exception:
            temp_png.unlink(missing_ok=True)
            self._reconcile()
            if image["status"] != "saved":
                raise
        return image

    def _reconcile(self) -> None:
        """恢复已完整写出的图片，未凑齐的保留为失败记录。"""
        if not any(image["status"] == "writing" for image in self.doc["images"]):
            return
        archive = self.directory / "raw_ad.npz"
        keys = set()
        if archive.exists():
            with np.load(archive, allow_pickle=False) as ad:
                keys.update(ad.files)
        for image in self.doc["images"]:
            if image["status"] != "writing":
                continue
            tiff, png = (self.directory / image[f"{key}_path"] for key in ("tiff", "png"))
            if tiff.is_file() and png.is_file() and image["image_id"] in keys:
                image.update(status="saved", sha256={"tiff": sha256_file(str(tiff)), "png": sha256_file(str(png))})
                burst = next(item for item in self.doc["bursts"] if item["burst_id"] == image["burst_id"])
                if image["image_id"] not in burst["images"]:
                    burst["images"].append(image["image_id"])
            else:
                image["status"] = "incomplete"
                image["failure"] = "TIFF、PNG 或 AD 未全部提交"
                tiff.unlink(missing_ok=True)
                png.unlink(missing_ok=True)
                png.with_suffix(".png.part").unlink(missing_ok=True)

    def complete(self, details: dict, *, aborted: bool = False) -> dict:
        doc = self.doc
        if not doc or doc["status"] not in ("active", "finalizing", "completed", "aborted"):
            raise ValueError("没有可结束的采集轮次")
        if doc["status"] == "active":
            if not aborted and not doc["vote_revisions"]:
                raise ValueError("本轮问卷尚未提交，请先点「提交本轮」")
            if not aborted and (pending := missing_poses(doc)):
                raise ValueError(f"还需成功拍摄{'、'.join(pending)}，每种姿态至少一张")
            doc.update(self._details(doc["subject_id"], doc["station"], details))
            self._reconcile()
            doc.update(status="finalizing", intended_status="aborted" if aborted else "completed",
                       end_time_iso=wall_iso(), end_monotonic=time.monotonic())
            doc["details_saved_time_iso"] = doc["end_time_iso"]
            env = doc["environment"] or {}
            mark = p1.aware_time((doc["vote_anchor"] or {}).get("time_iso"))
            measurement = p1.aware_time(env.get("reading_time_iso"))
            delta = (measurement - mark).total_seconds() if measurement and mark else None
            doc["environment_timing"] = {"reading_minus_vote_s": delta,
                                         "within_60_s": abs(delta) <= 60 if delta is not None else None}
        self._write()
        self._update_table()
        doc["status"] = doc["intended_status"]
        try:
            self._write()
        except OSError:
            doc["status"] = "finalizing"
            raise
        return doc

    def recover_interrupted(self) -> int:
        """输出目录加锁后重建已中断场次的收尾索引，不跨进程推算时间。"""
        count = 0
        for doc in visits(self.root):
            if doc.get("status") not in ("active", "finalizing"):
                continue
            self.doc = doc
            try:
                self._reconcile()
                if doc["status"] == "active":
                    doc.update(intended_status="interrupted", recovered_time_iso=wall_iso())
                self._write()
                self._update_table()
                doc["status"] = doc["intended_status"]
                self._write()
                count += 1
            finally:
                self.doc = None
        return count

    def _update_table(self) -> None:
        if (self.doc.get("workflow_version") == WORKFLOW_VERSION
                and self.doc.get("intended_status") != "completed"):
            return
        self._verify_committed()
        path = self.root / "samples.csv"
        rows = {}
        if path.exists():
            with path.open(newline="", encoding="utf-8-sig") as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != list(CSV_FIELDS):
                    raise ValueError("总表表头与 P1 v2 不符，请检查输出目录")
                rows = {row["image_id"]: row for row in reader}
        for row in sample_rows(self.doc):
            rows[row["image_id"]] = row
        write_csv_atomic(str(path), CSV_FIELDS, ([row.get(key) for key in CSV_FIELDS] for row in rows.values()))

    def _verify_committed(self) -> None:
        committed = [image for image in self.doc["images"] if image["status"] == "saved"]
        if not committed:
            return
        with np.load(self.directory / "raw_ad.npz", allow_pickle=False) as archive:
            for image in committed:
                image_id = image["image_id"]
                array = archive[image_id]
                if array.dtype != np.uint16 or array.shape != (image["height"], image["width"]):
                    raise ValueError(f"{image_id} 的原始 AD 类型或尺寸错误")
                for extension in ("tiff", "png"):
                    file = self.directory / image[f"{extension}_path"]
                    if sha256_file(str(file)) != image["sha256"][extension]:
                        raise ValueError(f"{file.name} 文件校验失败")

    def handoff(self) -> None:
        if self.doc["status"] not in ("completed", "aborted"):
            raise ValueError("请先完成或中止到访")
        self.doc = None


def sample_rows(doc: dict):
    vote = doc["vote_revisions"][-1] if doc["vote_revisions"] else None
    anchor = doc["vote_anchor"]
    profile, env = doc["profile"], doc.get("environment") or {}
    for image in doc["images"]:
        if image["status"] != "saved":
            continue
        yield {
            **{key: image[key] for key in ("image_id", "pose", "burst_id", "burst_seq", "source_time_iso")},
            **{key: doc[key] for key in ("subject_id", "visit_id")},
            **{key: doc["station"][key] for key in ("location", "distance_m")},
            **{key: profile.get(key) for key in ("age", "sex", "height_cm", "weight_kg", "bmi")},
            **{key: env.get(key) for key in p1.ENV_FIELDS},
            **{key.lower(): vote["answers"][key]["code"] if vote else None for key in SCALE_KEYS},
            **{f"{key}_path": f"{doc['visit_id']}/{image[f'{key}_path']}" for key in ("tiff", "png")},
            "vote_id": vote["vote_id"] if vote else None, "scale_version": doc["scale"]["version"],
            "vote_time_iso": anchor["time_iso"] if anchor else None,
            "delta_s": round(image["source_recv_monotonic"] - anchor["monotonic"], 6) if anchor else None,
            "clo": doc["clo_estimate"]["clo"], "building_stay": doc["building_stay"]["code"],
            "sharing_scope": doc["consent"]["sharing_scope"],
        }
