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
    parser = argparse.ArgumentParser(prog="python -m acq", description="AT600P 冬季 P1 快采")
    parser.add_argument("--preset", choices=("winter_p1_v2",), default="winter_p1_v2", help="协议版本")
    parser.add_argument("--mock", action="store_true", help="使用模拟相机")
    parser.add_argument("--output", default="WinterP1", help="输出目录")
    parser.add_argument("--operator", default="", help="操作员编号")
    parser.add_argument("--host", help=f"相机 IP（默认 {defaults.host}）")
    parser.add_argument("--user", default=defaults.user, help="相机用户名（默认 %(default)s）")
    parser.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径")
    parser.add_argument("--video-connection", choices=("tap", "dual"), default="tap",
                        help="预览连接方式")
    parser.add_argument("--p1-consent", help="同意说明 JSON（正式模式默认读取 approved_consent.json）")
    parser.add_argument("--log", help="运行日志路径")
    args = parser.parse_args(argv)
    password = "" if args.mock else os.environ.get("ACQ_CAMERA_PASSWORD") or defaults.password

    logs.setup_logging(args.log)
    logs.install_exception_hooks()
    try:
        from .p1_shutter import consent_statement

        consent_path = args.p1_consent
        if not args.mock and consent_path is None and Path("approved_consent.json").is_file():
            consent_path = "approved_consent.json"
        statement = consent_statement(consent_path, args.mock)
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
        window = ShutterWindow(config, build_controller(config), statement)
        window.show()
        return int(app.exec())
    except Exception as exc:
        logging.getLogger(__name__).error("启动失败：%s", redact(exc, [password]))
        return 1
