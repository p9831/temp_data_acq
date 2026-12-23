"""Start the winter P1 v2 desktop application."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from . import logs
from .config import AppConfig, CameraConnectionConfig
from .util import redact


def build_controller(config: AppConfig):
    from .controller import AcquisitionController

    if config.mock:
        from .backends.mock import MockBackend as Backend
    else:
        from .backends.real import RealBackend as Backend
    return AcquisitionController(config, backend=Backend(config.camera))


def main(argv: list[str] | None = None) -> int:
    defaults = CameraConnectionConfig()
    output_root = str(Path(sys.executable).resolve().parent / "WinterP1") if getattr(sys, "frozen", False) else "WinterP1"
    parser = argparse.ArgumentParser(prog="python -m acq", description="AT600P 冬季 P1 快采")
    parser.add_argument("--preset", choices=("winter_p1_v2",), default="winter_p1_v2", help="协议版本")
    parser.add_argument("--mock", action="store_true", help="使用模拟相机")
    parser.add_argument("--output", default=output_root, help="输出目录")
    parser.add_argument("--operator", default="", help="操作员编号")
    parser.add_argument("--host", help=f"相机 IP（默认 {defaults.host}）")
    parser.add_argument("--user", default=defaults.user, help="相机用户名（默认 %(default)s）")
    parser.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径")
    parser.add_argument("--video-connection", choices=("tap", "dual"), default="tap",
                        help="预览连接方式")
    parser.add_argument("--log", help="运行日志路径")
    args = parser.parse_args(argv)
    password = "" if args.mock else os.environ.get("ACQ_CAMERA_PASSWORD") or defaults.password

    logs.setup_logging(args.log)
    logs.install_exception_hooks()
    try:
        from PySide6.QtWidgets import QApplication
        from .ui.p1_shutter_window import ShutterWindow

        camera = CameraConnectionConfig(
            host=args.host or ("mock" if args.mock else defaults.host), user=args.user, password=password,
            ffmpeg_path=args.ffmpeg, video_connection=args.video_connection,
        )
        config = AppConfig(mock=args.mock, output_root=args.output, operator=args.operator, camera=camera)
        app = QApplication.instance() or QApplication(sys.argv[:1])
        app.setApplicationName("AT600P 冬季 P1 快采")
        app.setOrganizationName("AT600P-Acq")
        window = ShutterWindow(config, build_controller(config))
        window.show()
        logging.getLogger(__name__).info("采集界面已就绪（%s）", "模拟相机" if args.mock else "AT600P")
        return int(app.exec())
    except Exception as exc:
        logging.getLogger(__name__).error("启动失败：%s", redact(exc, [password]))
        return 1
