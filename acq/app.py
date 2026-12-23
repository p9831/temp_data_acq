"""Start the winter P1 v2 desktop application."""

from __future__ import annotations

import argparse
import logging
import os
import sys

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
    parser = argparse.ArgumentParser(prog="python -m acq", description="AT600P 冬季 P1 快采")
    parser.add_argument("--preset", choices=("winter_p1_v2",), default="winter_p1_v2", help="协议版本")
    parser.add_argument("--mock", action="store_true", help="使用模拟相机")
    parser.add_argument("--output", default="WinterP1", help="输出目录")
    parser.add_argument("--operator", default="", help="操作员编号")
    parser.add_argument("--host", help="真实相机 IP")
    parser.add_argument("--user", default="admin", help="相机用户名")
    parser.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径")
    parser.add_argument("--video-connection", choices=("tap", "dual"), default="tap",
                        help="预览连接方式")
    parser.add_argument("--p1-consent", help="经研究负责人确认的同意说明 JSON")
    parser.add_argument("--log", help="运行日志路径")
    args = parser.parse_args(argv)
    password = os.environ.get("ACQ_CAMERA_PASSWORD", "")
    if not args.mock and (not args.host or not password or not args.p1_consent):
        parser.error("真实相机需要 --host、ACQ_CAMERA_PASSWORD 和 --p1-consent")

    logs.setup_logging(args.log)
    logs.install_exception_hooks()
    try:
        from .p1_shutter import consent_statement

        statement = consent_statement(args.p1_consent, args.mock)
        if statement is None:
            raise ValueError("同意说明必须包含非空字符串 version 和 text")
        if not args.mock:
            from .ffmpeg import resolve_ffmpeg
            args.ffmpeg = resolve_ffmpeg(args.ffmpeg)
        from PySide6.QtWidgets import QApplication
        from .ui.p1_shutter_window import ShutterWindow

        camera = CameraConnectionConfig(
            host=args.host or "mock", user=args.user, password=password if not args.mock else "",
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
