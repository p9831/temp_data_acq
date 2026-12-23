"""真实或模拟 AT600P 相机的接口。"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .models import (
    CalibrationSnapshot,
    CameraConfigSnapshot,
    CameraSettings,
    DeviceInfo,
    FocusState,
    TempFrame,
    VideoFrame,
    VideoHealth,
)


# --------------------------------------------------------------------------- 异常
class BackendError(RuntimeError):
    """相机后端一般错误。"""


class ConnectionLostError(BackendError):
    """取流中断 / 连接丢失（需要重连并建立新片段）。"""


class CalibrationFailedError(BackendError):
    """标定失败或质量不合格（不得继续输出看似正常的温度）。"""


@runtime_checkable
class CameraBackend(Protocol):
    """真实相机或模拟源必须实现的接口。

    线程约定：``read_temp_frame`` 只允许由 ``CameraHub`` 的后台读线程调用；
    ``get_video_frame*`` 可能在写入线程调用；其余控制方法由控制线程/UI 调用，
    实现方需自行保证必要的锁，避免控制命令与取流相互破坏。
    """

    name: str
    is_mock: bool

    @property
    def connection_id(self) -> str:
        """当前连接实例 ID；每次重连/重启取流应变化。"""

    @property
    def device(self) -> DeviceInfo | None: ...

    # ------------------------------------------------------------ 生命周期
    def connect(self) -> DeviceInfo:
        """登录、读取设备信息；不启动取流。"""

    def disconnect(self) -> None:
        """停止取流并释放资源。"""

    def start_stream(self) -> None:
        """启动温度/视频取流。控制器随后执行首次标定。"""

    def stop_stream(self) -> None:
        """停止取流（保留连接控制通道，便于重连）。"""

    def stream_health(self) -> dict[str, Any]:
        """连接/收流健康状态（错误、RTP 统计、最后帧时间等）。"""

    # ------------------------------------------------------------ 配置/标定/聚焦
    def read_config(self) -> CameraConfigSnapshot:
        """从设备读回实际配置（不得用本地缓存冒充）。"""

    def apply_config(self, settings: CameraSettings) -> CameraConfigSnapshot:
        """写入完整配置并读回实际值；成功后旧标定失效，必须重新标定。"""

    def auto_focus(self, lenstype: int | None = None) -> FocusState: ...

    def lock_focus(self) -> FocusState: ...

    def get_focus(self) -> FocusState: ...

    def nudge_focus(self, shottype: int = 1, adjusttype: int = 1) -> FocusState: ...

    def focus_preset(self, num: int) -> FocusState: ...

    def calibrate(self) -> CalibrationSnapshot:
        """执行 AD→°C 标定；质量不合格必须抛 CalibrationFailedError。"""

    def validate(self) -> dict[str, Any]:
        """用相机自身区域温度校验当前标定。"""

    # ------------------------------------------------------------ 温度帧（单一读线程）
    def read_temp_frame(self, timeout: float = 2.0) -> TempFrame | None:
        """读取一帧温度数据；超时返回 None，连接丢失抛 ConnectionLostError。"""

    # ------------------------------------------------------------ 视频帧
    def get_video_frame(self, timeout: float = 0.5) -> VideoFrame | None:
        """最新的相机渲染帧；断流/过期返回 None（不得返回旧帧）。"""

    def get_video_frame_after(self, monotonic_ts: float, timeout: float = 2.0) -> VideoFrame | None:
        """等待一帧在给定接收单调时间之后到达的视频帧。"""

    def video_health(self) -> VideoHealth: ...
