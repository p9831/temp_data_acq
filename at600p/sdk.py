"""AT600P 纯 Python SDK 高层接口。

典型用法::

    from at600p.sdk import AT600P

    with AT600P("192.168.1.123", "admin", "admin") as cam:
        cam.configure_dataset()          # 固定 AGC/温宽/铁红/关 OSD
        cam.start_stream()               # 开 RTSP + 视频 + 自动标定
        frame = cam.read_frame()         # 最新一帧逐像素温度
        print(frame.stats())
        cam.save_snapshot("captures")    # CSV + PNG/JPG（严格模式）

可靠性约定：
- 温度帧由后台接收线程持续收流，read_frame() 默认取最新帧并丢弃积压；
- 每帧带 RTP 源时间戳、接收单调时钟、帧序号；
- 图片与温度帧按接收时钟配对，超出 max_pair_delta 显式失败；
- 标定必须通过质量门槛 + 留出验证，否则抛 CalibrationError，不覆盖现有模型；
- 修改测温参数会使标定失效；
- 保存默认严格：请求的 CSV/PNG/JPG 缺一即抛 SaveError。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from .camera import CameraAPI, CameraError
from .h265 import H265Decoder
from .live import (
    HEIGHT,
    WIDTH,
    Calibration,
    CalibrationError,
    FrameError,
    ThermalFrame,
    ad_region_mean,
    assess_calibration,
    decode_ad,
    fit_calibration,
    region_grid,
)
from .render import render_temps
from .rtsp import DEFAULT_URL, RTSPClient, RTSPError
from .save import SaveError, save_snapshot, write_report_csv
from .video import VideoGrabber

DEFAULT_HOST = "192.168.1.123"
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "admin"

PALETTE_IRON = 4

VIDEO_MODES = ("rtsp", "pipe", "none")


@dataclass
class CameraConfig:
    agc: str = "manual"          # manual | auto0 | auto1
    brightness: int = 224
    contrast: int = 146
    palette: int = PALETTE_IRON
    stretch_low: float = 20.0
    stretch_high: float = 40.0
    stretch_auto: bool = False
    osd: bool = False
    emissivity: float = 1.0
    transmittance: float = 1.0
    reflected_temp: float = 25.0
    ambient_temp: float = 25.0
    distance: float = 2.0
    temperature_range: int = 0


# 测温参数合法范围（与相机 API 一致）
_EMISSIVITY_RANGE = (0.01, 1.0)
_DISTANCE_MIN = 0.01
_TRANSMITTANCE_RANGE = (0.01, 1.0)
_BRIGHTNESS_RANGE = (0, 255)
_CONTRAST_RANGE = (0, 255)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class AT600P:
    """AT600P 相机 SDK：控制 + 测温数据流 + 保存。"""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        user: str = DEFAULT_USER,
        password: str = DEFAULT_PASSWORD,
        rtsp_url: str | None = None,
        ffmpeg: str | None = None,
        recalibrate_interval: float = 60.0,
        video_mode: str = "rtsp",
        max_pair_delta: float = 1.0,
        pair_timeout: float = 2.0,
        max_video_age: float = 1.0,
        image_source: str = "camera",
    ):
        if video_mode not in VIDEO_MODES:
            raise ValueError(f"video_mode 只能是 {VIDEO_MODES}")
        if image_source not in ("camera", "render"):
            raise ValueError("image_source 只能是 camera/render")
        self.host = host
        self.user = user
        self.password = password
        self.rtsp_url = rtsp_url or f"rtsp://{user}:{password}@{host}:554/cam/realmonitor?channel=1&subtype=0"
        self.ffmpeg = ffmpeg
        self.recalibrate_interval = recalibrate_interval
        self.video_mode = video_mode
        self.max_pair_delta = max_pair_delta
        self.pair_timeout = pair_timeout
        self.max_video_age = max_video_age
        self.image_source = image_source
        self.api = CameraAPI(host)
        self.rtsp = RTSPClient(self.rtsp_url)
        self.video: VideoGrabber | None = None
        self.decoder: H265Decoder | None = None
        self.calibration: Calibration | None = None
        self.config = CameraConfig()
        self.config_applied = False
        self._fingerprint_cache: dict | None = None
        self.device: dict = {}
        self._last_calibration_at = 0.0
        self._video_started = False
        self._decoder_started = False

    # ------------------------------------------------------------ 连接
    def connect(self) -> "AT600P":
        self.api.login(self.user, self.password)
        self.device = self.api.device_info()
        return self

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # ------------------------------------------------------------ 配置
    def _measurement_fingerprint(self) -> dict:
        """影响测温/标定的设备参数（从设备读回的实际值）。"""
        return {
            "temperature_range": self.api.get_temperature_range(),
            "emissivity": self.api.get_emissivity(),
            "distance": self.api.get_distance(),
            "reflected_temp": self.api.get_reflected_temperature(),
            "ambient_temp": self.api.get_atmospheric_temperature(),
            "transmittance": self.api.get_transmissivity(),
        }

    def _invalidate_calibration(self, reason: str) -> None:
        if self.calibration is not None:
            self.calibration = None
            self._last_calibration_at = 0.0

    def configure_dataset(
        self,
        agc: str = "manual",
        brightness: int = 224,
        contrast: int = 146,
        palette: int = PALETTE_IRON,
        stretch_low: float = 20.0,
        stretch_high: float = 40.0,
        stretch_auto: bool = False,
        osd: bool = False,
        **params,
    ) -> CameraConfig:
        """把相机固定到适合数据采集的状态（默认手动 AGC + 固定温宽 + 铁红 + 关 OSD）。

        所有输入先验证；写完后从设备读回实际值，只有成功才更新本地配置缓存。
        修改测温参数会使已有标定失效。
        """
        _require(agc in ("manual", "auto0", "auto1"), "agc 只能是 manual/auto0/auto1")
        _require(_BRIGHTNESS_RANGE[0] <= brightness <= _BRIGHTNESS_RANGE[1], "brightness 超出 0~255")
        _require(_CONTRAST_RANGE[0] <= contrast <= _CONTRAST_RANGE[1], "contrast 超出 0~255")
        _require(palette >= 0, "palette 必须 >= 0")
        _require(stretch_low < stretch_high, "stretch_low 必须小于 stretch_high")

        # 任何测温配置写入前先让旧标定失效；中途失败时设备可能已处于不确定状态
        self._invalidate_calibration("configure_dataset 开始")
        self._fingerprint_cache = None
        self.config_applied = False
        self.rtsp.clear_buffer()

        cfg = CameraConfig(
            agc=agc, brightness=brightness, contrast=contrast, palette=palette,
            stretch_low=stretch_low, stretch_high=stretch_high,
            stretch_auto=stretch_auto, osd=osd,
        )
        known = {f for f in cfg.__dataclass_fields__ if f not in ("agc", "brightness", "contrast", "palette", "stretch_low", "stretch_high", "stretch_auto", "osd")}
        for key, value in params.items():
            if key not in known:
                raise TypeError(f"未知配置参数: {key}")
            setattr(cfg, key, value)
        self._validate_measurement_params(cfg)

        # 应用
        try:
            self._apply_agc(cfg.agc, cfg.brightness, cfg.contrast)
            self.api.set_palette(cfg.palette)
            self.api.set_stretch(cfg.stretch_low, cfg.stretch_high, manual=not cfg.stretch_auto)
            self.api.set_temp_osd(cfg.osd)
            self.api.set_pre_overlay(cfg.osd)
            if not cfg.osd:
                self.api.clear_titles()
            self.api.choose_temperature_range(cfg.temperature_range)
            self.api.set_emissivity(cfg.emissivity)
            self.api.set_transmittance(cfg.transmittance)
            self.api.set_reflected_temperature(cfg.reflected_temp)
            self.api.set_atmospheric_temperature(cfg.ambient_temp)
            self.api.set_distance(cfg.distance)
            self.api.set_temp_data_param(True, 25)

            # 读回实际值，避免缓存与设备不一致
            actual = self._read_actual_config()
        except Exception:
            # 配置中途失败：设备状态未知，旧标定不得继续使用
            self.calibration = None
            self._fingerprint_cache = None
            self.config_applied = False
            self.rtsp.clear_buffer()
            raise
        self.config = actual
        self.config_applied = True
        self._fingerprint_cache = self._measurement_fingerprint()
        self.calibration = None
        self.rtsp.clear_buffer()
        return actual

    def _validate_measurement_params(self, cfg: CameraConfig) -> None:
        lo, hi = _EMISSIVITY_RANGE
        _require(lo <= cfg.emissivity <= hi, f"emissivity 超出 {lo}~{hi}")
        lo, hi = _TRANSMITTANCE_RANGE
        _require(lo <= cfg.transmittance <= hi, f"transmittance 超出 {lo}~{hi}")
        _require(cfg.distance >= _DISTANCE_MIN, f"distance 必须 >= {_DISTANCE_MIN}m")
        _require(-40 <= cfg.reflected_temp <= 300, "reflected_temp 超出 -40~300°C")
        _require(-40 <= cfg.ambient_temp <= 300, "ambient_temp 超出 -40~300°C")
        _require(cfg.temperature_range >= 0, "temperature_range 必须 >= 0")

    def _apply_agc(self, agc: str, brightness: int, contrast: int) -> None:
        if agc == "manual":
            self.api.set_agc(0, brightness, contrast)
        elif agc == "auto0":
            self.api.set_agc(1)
        elif agc == "auto1":
            self.api.set_agc(2)

    def _read_actual_config(self) -> CameraConfig:
        agc = self.api.get_agc()
        low, high, on = self.api.get_stretch()
        osd = self.api.get_temp_osd()
        return CameraConfig(
            agc={0: "manual", 1: "auto0", 2: "auto1"}.get(agc["mode"], "manual"),
            brightness=agc["brightness"],
            contrast=agc["contrast"],
            palette=self.api.get_palette(),
            stretch_low=low / 10000.0,
            stretch_high=high / 10000.0,
            stretch_auto=not bool(on),
            osd=bool(osd.get("FrameEnable") or osd.get("AvgEnable")),
            emissivity=self.api.get_emissivity() / 10000.0,
            transmittance=self.api.get_transmissivity() / 10000.0,
            reflected_temp=self.api.get_reflected_temperature() / 10000.0,
            ambient_temp=self.api.get_atmospheric_temperature() / 10000.0,
            distance=self.api.get_distance() / 10000.0,
            temperature_range=self.api.get_temperature_range(),
        )

    def set_stretch(self, low: float, high: float, auto: bool = False) -> tuple[int, int, bool]:
        _require(low < high, "low 必须小于 high")
        low_raw, high_raw, on = self.api.set_stretch(low, high, manual=not auto)
        self.config.stretch_low = low_raw / 10000.0
        self.config.stretch_high = high_raw / 10000.0
        self.config.stretch_auto = not bool(on)
        return low_raw, high_raw, on

    def set_palette(self, palette: int) -> None:
        _require(palette >= 0, "palette 必须 >= 0")
        self.api.set_palette(palette)
        self.config.palette = self.api.get_palette()

    def set_agc(self, agc: str, brightness: int | None = None, contrast: int | None = None) -> None:
        _require(agc in ("manual", "auto0", "auto1"), "agc 只能是 manual/auto0/auto1")
        if brightness is not None:
            _require(0 <= brightness <= 255, "brightness 超出 0~255")
        if contrast is not None:
            _require(0 <= contrast <= 255, "contrast 超出 0~255")
        b = self.config.brightness if brightness is None else brightness
        c = self.config.contrast if contrast is None else contrast
        self._apply_agc(agc, b, c)
        actual = self.api.get_agc()
        self.config.agc = {0: "manual", 1: "auto0", 2: "auto1"}.get(actual["mode"], agc)
        self.config.brightness = actual["brightness"]
        self.config.contrast = actual["contrast"]

    # ------------------------------------------------------------ 聚焦
    def get_focus(self) -> dict:
        return self.api.get_focus()

    def nudge_focus(self, shottype: int = 1, adjusttype: int = 1) -> dict:
        self.api.drive_focus(shottype, adjusttype)
        if adjusttype == 0:
            time.sleep(0.3)
            self.api.stop_focus()
        return self.api.get_focus()

    def focus_preset(self, num: int) -> dict:
        self.api.focus_preset(num)
        time.sleep(0.5)
        return self.api.get_focus()

    def auto_focus(self, lenstype: int | None = None, timeout: float = 15.0) -> dict:
        """执行桌面 TAS 同款单次对焦，停止电机后读回最终位置。

        显式提供 ``lenstype`` 时使用旧网页接口，以兼容其它固件。
        """
        initial_pos = self.api.get_focus_position()
        if lenstype is None:
            self.api.trigger_tas_auto_focus()
        else:
            self.api.auto_focus(lenstype)
        started = time.monotonic()
        deadline = started + max(2.0, float(timeout))
        last_pos = initial_pos
        moved = False
        stable_since: float | None = None
        last_read_error: CameraError | None = None
        try:
            while time.monotonic() < deadline:
                time.sleep(0.2)
                try:
                    pos = self.api.get_focus_position()
                except CameraError as exc:
                    # 固件对焦时会暂时阻塞位置查询，待它恢复后重新判稳。
                    stable_since = None
                    last_read_error = exc
                    continue
                last_read_error = None
                now = time.monotonic()
                moved = moved or pos != initial_pos
                if stable_since is None or pos != last_pos:
                    last_pos = pos
                    stable_since = now
                if moved and now - started >= 2.0 and now - stable_since >= 0.8:
                    break
            else:
                detail = f"，最后一次读取失败: {last_read_error}" if last_read_error else ""
                reason = "未读到稳定的电机位置" if moved else "未观察到电机位置变化"
                raise CameraError(f"单次对焦未确认完成: {reason}{detail}。请检查预览。")
        except (CameraError, KeyboardInterrupt):
            try:
                self.api.stop_focus()
            except CameraError:
                pass
            raise
        else:
            self.api.stop_focus()
            return self.api.get_focus()

    def lock_focus(self) -> dict:
        """停止聚焦电机并返回当前位置，用于固定焦距。"""
        try:
            self.api.stop_focus()
        except CameraError:
            pass
        return self.api.get_focus()

    # ------------------------------------------------------------ 数据流
    def start_stream(self, *, auto_calibrate: bool = True) -> "AT600P":
        if self.rtsp.opened:
            raise RTSPError("数据流已经启动")
        if self.video_mode == "pipe":
            self.decoder = H265Decoder(self.ffmpeg)
            self.decoder.start()
            self._decoder_started = True
            self.rtsp.video_handler = self.decoder.feed
        elif self.video_mode == "rtsp":
            self.video = VideoGrabber(self.rtsp_url, ffmpeg=self.ffmpeg, max_age=self.max_video_age)
            self.video.start()
            self._video_started = True
        self.rtsp.open()
        if auto_calibrate and self.calibration is None:
            self.calibrate()
        return self

    def clear_buffer(self) -> None:
        self.rtsp.clear_buffer()

    def _next_ad(self, timeout: float = 5.0):
        rec = self.rtsp.read_frame_record(timeout=timeout, latest=True)
        if rec is None:
            raise FrameError("读取测温数据帧超时")
        return decode_ad(rec.data), rec

    def _read_calibration_regions(self, rects) -> tuple[list[float], list[float]]:
        """用查询前后的新帧确认区域温度与稳定场景相对应。"""
        self.rtsp.clear_buffer()
        before, _ = self._next_ad(timeout=5.0)
        stats = self.api.region_temps(rects)
        # 丢弃查询期间入队的帧，等待查询结束之后的新帧。
        self.rtsp.clear_buffer()
        if len(stats) != len(rects):
            raise CalibrationError(f"区域温度数量 {len(stats)} != {len(rects)}")
        if any(item.get("Ret", 0) != 0 for item in stats):
            raise CalibrationError("区域温度返回 Ret != 0")
        try:
            temps = [item["Avg"] / 10.0 - 273.15 for item in stats]
        except (KeyError, TypeError) as exc:
            raise CalibrationError("区域温度字段缺失或无效") from exc
        if any(not math.isfinite(temp) for temp in temps):
            raise CalibrationError("区域温度不是有限数值")
        after, _ = self._next_ad(timeout=5.0)
        means = [ad_region_mean(after, rect) for rect in rects]
        drift = max(abs(ad_region_mean(before, rect) - mean)
                    for rect, mean in zip(rects, means))
        if drift > 8:
            raise CalibrationError(f"测量期间场景变化过大（AD 漂移 {drift:.1f}），请等画面稳定")
        return means, temps

    def calibrate(self, rows: int = 5, cols: int = 5, frames: int = 1) -> Calibration:
        """用相机区域平均温度拟合 AD→°C。

        质量门槛：锚点数量、AD/温度跨度、斜率范围、拟合残差、留出验证。
        不通过则抛 CalibrationError，不会覆盖当前标定。
        """
        if not self.rtsp.opened:
            raise FrameError("标定前需要先 start_stream()")
        if not (1 <= rows <= HEIGHT and 1 <= cols <= WIDTH and frames >= 1):
            raise ValueError("标定网格尺寸和帧数必须有效")
        rects = region_grid(rows, cols)
        fingerprint = self._measurement_fingerprint()
        self._fingerprint_cache = fingerprint
        ad_means: list[float] = []
        temps_c: list[float] = []
        collected = 0
        last_reason = "未知原因"
        for _ in range(max(3, frames * 3)):
            try:
                means, values = self._read_calibration_regions(rects)
            except CalibrationError as exc:
                last_reason = str(exc)
                continue
            ad_means.extend(means)
            temps_c.extend(values)
            collected += 1
            if collected >= frames:
                break
        if collected < frames:
            raise CalibrationError(f"标定失败：{last_reason}")

        cal = fit_calibration(ad_means, temps_c, fingerprint=fingerprint)
        reasons = assess_calibration(cal)
        # 留出验证：用一部分锚点拟合，另一部分检查
        if len(ad_means) >= 12:
            idx = list(range(len(ad_means)))
            # 留出点分布在各行各列。同一位置跨帧保持相同分组。
            val_idx = {i for i in idx if (i // cols % rows + i % cols) % 4 == 0}
            cal_idx = [i for i in idx if i not in val_idx]
            try:
                hold = fit_calibration([ad_means[i] for i in cal_idx], [temps_c[i] for i in cal_idx])
                errs = [abs(hold.a * ad_means[i] + hold.b - temps_c[i]) for i in val_idx]
                hold_mae = sum(errs) / len(errs)
                hold_max = max(errs)
                if hold_mae > 0.8:
                    reasons.append(f"留出验证 MAE {hold_mae:.2f}°C > 0.8°C")
                if hold_max > 2.0:
                    reasons.append(f"留出验证最大误差 {hold_max:.2f}°C > 2.0°C")
            except ValueError as exc:
                reasons.append(f"留出验证失败: {exc}")
        if reasons:
            raise CalibrationError("标定质量不合格: " + "; ".join(reasons))
        self.calibration = cal
        self._last_calibration_at = time.monotonic()
        return cal

    def maybe_recalibrate(self) -> bool:
        if self.recalibrate_interval <= 0 or self.calibration is None:
            return False
        if time.monotonic() - self._last_calibration_at < self.recalibrate_interval:
            return False
        self.calibrate()
        return True

    def read_frame(self, timeout: float = 5.0) -> ThermalFrame:
        if self.calibration is None:
            raise FrameError("尚未标定；请先 start_stream() 或成功 calibrate()")
        if self._fingerprint_cache is not None and self.calibration.fingerprint != self._fingerprint_cache:
            self._invalidate_calibration("测温参数已变化")
            raise FrameError("测温参数已变化，标定已失效；请重新 configure_dataset()/calibrate()")
        if self.recalibrate_interval > 0 and \
                time.monotonic() - self._last_calibration_at >= self.recalibrate_interval:
            self.calibrate()
        ad, rec = self._next_ad(timeout=timeout)
        return ThermalFrame(
            ad=ad, calibration=self.calibration,
            rtp_ts=rec.rtp_ts, recv_ts=rec.recv_ts, frame_id=rec.seq,
        )

    # ------------------------------------------------------------ 图像
    def video_health(self) -> dict:
        if self._decoder_started and self.decoder is not None:
            return self.decoder.health()
        if self._video_started and self.video is not None:
            return self.video.health()
        return {"running": False, "error": "视频未启动", "latest_ts": 0.0, "age": None}

    def latest_video(self, timeout: float = 2.0) -> bytes | None:
        if self._decoder_started and self.decoder is not None:
            return self.decoder.get_latest(timeout)
        if self._video_started and self.video is not None:
            return self.video.get_latest(timeout)
        return None

    def _video_frame_after(self, monotonic_ts: float) -> tuple[bytes, float]:
        if self._decoder_started and self.decoder is not None:
            rec = self.decoder.get_frame_after_record(monotonic_ts, timeout=self.pair_timeout)
        elif self._video_started and self.video is not None:
            rec = self.video.get_frame_after_record(monotonic_ts, timeout=self.pair_timeout)
        else:
            raise SaveError("video_mode=none：没有视频帧可用于图片保存")
        if rec is None:
            raise SaveError("无法取得与温度帧配对的视频帧（视频断流或超时）")
        return rec[0], rec[1]

    # ------------------------------------------------------------ 保存
    def snapshot(
        self,
        out_dir: str,
        stem: str | None = None,
        fmt: tuple[str, ...] = ("csv", "png", "jpg"),
        frame: ThermalFrame | None = None,
        width: int = WIDTH,
        height: int = HEIGHT,
        meta: dict | None = None,
        strict: bool = True,
        overwrite: bool = False,
    ) -> dict[str, str]:
        fmt = tuple(fmt)
        needs_video = "png" in fmt or "jpg" in fmt
        if needs_video and self.video_mode == "none" and self.image_source != "render":
            raise SaveError("video_mode=none 不能保存相机图片；请用 image_source='render' 或改为 csv")
        frame = frame or self.read_frame()
        if self._fingerprint_cache is not None and frame.calibration.fingerprint != self._fingerprint_cache:
            raise FrameError("温度帧的标定与当前测温参数不一致")
        frame_age = time.monotonic() - frame.recv_ts
        if frame_age > max(self.max_video_age, self.max_pair_delta):
            raise FrameError(f"温度帧已过期（{frame_age:.2f}s），拒绝与当前画面配对保存")
        rgb = None
        video_ts = None
        pair_delta = None
        if needs_video and self.image_source == "render":
            # 用同一温度帧自渲染：与温度数据 100% 同帧
            rgb = render_temps(frame.temps, frame.width, frame.height, palette="iron",
                               tmin=self.config.stretch_low, tmax=self.config.stretch_high)
            video_ts = frame.recv_ts
            pair_delta = 0.0
        elif needs_video:
            rgb, video_ts = self._video_frame_after(frame.recv_ts)
            pair_delta = video_ts - frame.recv_ts
            if pair_delta > self.max_pair_delta:
                raise SaveError(
                    f"图片与温度帧时间差 {pair_delta:.2f}s 超过上限 {self.max_pair_delta}s")
        base_meta = {
            "device": self.device,
            "stats": {k: round(v, 3) for k, v in frame.stats().items()},
            "agc": self.config.agc,
            "palette": self.config.palette,
            "stretch": [self.config.stretch_low, self.config.stretch_high, self.config.stretch_auto],
            "frame": {
                "frame_id": frame.frame_id,
                "rtp_ts": frame.rtp_ts,
                "recv_ts": frame.recv_ts,
                "video_ts": video_ts,
                "pair_delta": pair_delta,
                "image_source": self.image_source,
            },
            "calibration": frame.calibration.to_dict(),
        }
        if meta:
            base_meta.update(meta)
        try:
            base_meta["focus"] = self.api.get_focus()["position"]
        except Exception:  # noqa: BLE001
            pass
        return save_snapshot(
            out_dir, frame.temps, rgb,
            calibration=frame.calibration.to_dict(),
            meta=base_meta, stem=stem, width=width, height=height, fmt=fmt,
            emissivity=self.config.emissivity, transmittance=self.config.transmittance,
            reflected_temp=self.config.reflected_temp, ambient_temp=self.config.ambient_temp,
            distance=self.config.distance, ffmpeg=self.ffmpeg, strict=strict, overwrite=overwrite,
        )

    # 兼容 README/示例里的旧名字
    save_snapshot = snapshot

    def save_csv(self, path: str, frame: ThermalFrame | None = None) -> str:
        frame = frame or self.read_frame()
        if frame.calibration is None:
            raise FrameError("温度帧没有标定，拒绝导出")
        if self._fingerprint_cache is not None and frame.calibration.fingerprint != self._fingerprint_cache:
            raise FrameError("温度帧的标定与当前测温参数不一致，拒绝导出")
        if time.monotonic() - frame.recv_ts > max(self.max_video_age, self.max_pair_delta):
            raise FrameError("温度帧已过期，拒绝导出")
        fp = frame.calibration.fingerprint or {}
        write_report_csv(
            path, frame.temps,
            emissivity=fp.get("emissivity", int(round(self.config.emissivity * 10000))) / 10000.0,
            transmittance=fp.get("transmittance", int(round(self.config.transmittance * 10000))) / 10000.0,
            reflected_temp=fp.get("reflected_temp", int(round(self.config.reflected_temp * 10000))) / 10000.0,
            ambient_temp=fp.get("ambient_temp", int(round(self.config.ambient_temp * 10000))) / 10000.0,
            distance=fp.get("distance", int(round(self.config.distance * 10000))) / 10000.0,
        )
        return path

    # ------------------------------------------------------------ 校验
    def validate(self, rows: int = 5, cols: int = 5) -> dict:
        """用相机自己的区域温度校验当前标定；数据不完整时抛 CalibrationError。"""
        if self.calibration is None:
            raise FrameError("尚未标定")
        if not (1 <= rows <= HEIGHT and 1 <= cols <= WIDTH):
            raise ValueError("校验网格尺寸必须有效")
        rects = region_grid(rows, cols)
        means, temps = self._read_calibration_regions(rects)
        diffs = []
        details = []
        for rect, ad_mean, cam in zip(rects, means, temps):
            ours = self.calibration.a * ad_mean + self.calibration.b
            if not (math.isfinite(ours) and math.isfinite(cam)):
                raise CalibrationError("校验失败：温度不是有限数值")
            diffs.append(ours - cam)
            details.append({"rect": rect, "ours": round(ours, 3), "camera": round(cam, 3)})
        return {
            "ok": True,
            "n": len(diffs),
            "mae": round(sum(abs(d) for d in diffs) / len(diffs), 3),
            "max": round(max(abs(d) for d in diffs), 3),
            "bias": round(sum(diffs) / len(diffs), 3),
            "details": details,
        }

    # ------------------------------------------------------------ 关闭
    def close(self) -> None:
        try:
            self.rtsp.close()
        except Exception:  # noqa: BLE001
            pass
        if self.decoder is not None:
            try:
                self.decoder.stop()
            except Exception:  # noqa: BLE001
                pass
            self.decoder = None
            self._decoder_started = False
        if self.video is not None:
            try:
                self.video.stop()
            except Exception:  # noqa: BLE001
                pass
            self.video = None
            self._video_started = False
        try:
            self.api.logout()
        except Exception:  # noqa: BLE001
            pass
