"""相机伪彩预览控件。

预览只负责**界面显示**：相机铁红画面直接来自 ``VideoFrame.rgb``（相机 H265
解码后的无叠字帧）。这里叠加的「画面过期」边框、提示文字等只画在 Qt 控件上，
不会被写入任何保存图片；保存图由持久化/写入层独立生成。

线程约定：本模块的所有方法都只在 GUI 线程调用；后台线程只通过 Qt 信号把帧
交给主窗口，再由主窗口调用 :meth:`PreviewView.set_frame`。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

#: 画面过期判定（秒）的 UI 缺省值；主窗口会用配置里的 max_video_age_s 覆盖。
DEFAULT_STALE_AFTER_S = 1.0


def qimage_from_videoframe(frame: Any) -> QImage | None:
    """把 ``VideoFrame`` 转成 QImage；数据不合法时返回 None。

    不假设 ``frame.rgb`` 一定是 ``bytes``（后端可能给 ``bytearray``/memoryview）。
    QImage 不复制底层缓冲，这里立即 ``copy()``，避免帧对象释放后悬空。
    """
    if frame is None:
        return None
    rgb = getattr(frame, "rgb", None)
    width = int(getattr(frame, "width", 0) or 0)
    height = int(getattr(frame, "height", 0) or 0)
    if rgb is None or width <= 0 or height <= 0:
        return None
    if isinstance(rgb, memoryview):
        rgb = rgb.tobytes()
    elif isinstance(rgb, bytearray):
        rgb = bytes(rgb)
    elif not isinstance(rgb, bytes):
        try:
            rgb = bytes(rgb)
        except Exception:  # noqa: BLE001 - 非字节数据不能显示
            return None
    if len(rgb) < width * height * 3:
        return None
    image = QImage(rgb, width, height, width * 3, QImage.Format.Format_RGB888)
    if image.isNull():
        return None
    return image.copy()


class PreviewView(QWidget):
    """大尺寸相机预览；断流/帧过期时用红框和文字明确标记，不冒充实时画面。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("previewView")
        self.setMinimumSize(QSize(520, 380))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background-color: #101010;")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._image: QImage | None = None
        self._stale = True
        self._message = "尚未连接相机"
        self._frame_age_s: float | None = None
        self._resolution = ""

    # ------------------------------------------------------------------ 接口
    @property
    def has_image(self) -> bool:
        return self._image is not None and not self._image.isNull()

    @property
    def stale(self) -> bool:
        return self._stale

    @property
    def message(self) -> str:
        return self._message

    def image(self) -> QImage | None:
        return self._image

    def clear(self, message: str = "尚未连接相机") -> None:
        """清空画面（断开连接/启动时调用），不会保留最后一帧假装实时。"""
        self._image = None
        self._stale = True
        self._message = message
        self._frame_age_s = None
        self._resolution = ""
        self.update()

    def set_frame(
        self,
        frame: Any,
        *,
        stale: bool = False,
        message: str = "",
        age_s: float | None = None,
    ) -> None:
        """显示一帧；``frame=None`` 时保留上一帧但按断流样式标红。"""
        image = qimage_from_videoframe(frame)
        if image is not None:
            self._image = image
            self._resolution = f"{image.width()}×{image.height()}"
        elif frame is None and self._image is None:
            self._resolution = ""
        self._stale = bool(stale)
        self._message = message
        self._frame_age_s = age_s
        self.update()

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 回调命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#101010"))
        if self._image is not None:
            target = self._image.size()
            target.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            x = (self.width() - target.width()) // 2
            y = (self.height() - target.height()) // 2
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(
                self.rect().adjusted(x, y, -(self.width() - x - target.width()),
                                     -(self.height() - y - target.height())),
                self._image,
            )
        else:
            painter.setPen(QColor("#c8c8c8"))
            font = QFont()
            font.setPointSize(15)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "无预览画面")

        # 过期/断流：整块红框 + 底部说明。只属于界面装饰。
        if self._stale:
            pen = QPen(QColor("#e53935"))
            pen.setWidth(5)
            painter.setPen(pen)
            painter.drawRect(self.rect().adjusted(2, 2, -3, -3))

        lines: list[str] = []
        if self._message:
            lines.append(self._message)
        if self._frame_age_s is not None and self._frame_age_s >= 0:
            lines.append(f"帧龄 {self._frame_age_s:.1f}s")
        if self._resolution:
            lines.append(self._resolution)
        if lines:
            text = "   |   ".join(lines)
            font = QFont()
            font.setPointSize(10)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            width = metrics.horizontalAdvance(text) + 20
            height = metrics.height() + 10
            x = 8
            y = max(8, self.height() - height - 8)
            painter.fillRect(x, y, min(width, self.width() - 16), height,
                             QColor(0, 0, 0, 165))
            painter.setPen(QColor("#f5f5f5"))
            painter.drawText(x + 10, y + metrics.ascent() + 5, text)
        painter.end()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 回调命名
        return QSize(760, 560)
