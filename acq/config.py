from __future__ import annotations

from dataclasses import dataclass, field

from .clothing import default_clothing_catalog


@dataclass
class CameraConnectionConfig:
    host: str = "192.168.1.123"
    user: str = "admin"
    password: str = field(default="admin", repr=False)
    rtsp_url: str | None = None
    ffmpeg_path: str | None = None
    video_connection: str = "tap"       # tap | dual
    auto_recalibrate_interval_s: float = 0.0   # 0 = 只在操作员手动时重新标定
    max_pair_delta_s: float = 1.0
    max_temp_age_s: float = 1.0
    max_video_age_s: float = 1.0
    pair_timeout_s: float = 2.0
    lock_focus_on_connect: bool = True
    preview_fps: float = 12.0
    lens_focal_length_mm: float | None = None
    focus_note: str = ""


@dataclass
class StorageConfig:
    disk_stop_gb: float = 0.5


@dataclass
class UIConfig:
    window_width: int = 1366
    window_height: int = 768


@dataclass
class AppConfig:
    preset: str = "winter_p1_v2"
    mock: bool = False
    output_root: str = "WinterP1"
    operator: str = ""
    camera: CameraConnectionConfig = field(default_factory=CameraConnectionConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    clothing_catalog: dict = field(default_factory=default_clothing_catalog)
