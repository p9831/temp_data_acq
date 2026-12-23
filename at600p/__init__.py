"""AT600P 纯 Python SDK 运行子集（采集程序所需部分）。

仓库不包含 TAS/厂商 DLL、逆向取证脚本与离线 .irg 工具；这里只保留
``acq`` 采集程序运行所需的相机控制/RTSP/标定/保存模块。
"""

__version__ = "0.2.0"

from .camera import CameraAPI, CameraError  # noqa: F401
from .live import (  # noqa: F401
    Calibration,
    CalibrationError,
    FrameError,
    ThermalFrame,
    decode_ad,
    fit_calibration,
)
from .rtsp import RTSPClient, RTSPError  # noqa: F401
from .sdk import AT600P  # noqa: F401
from .save import SaveError  # noqa: F401
