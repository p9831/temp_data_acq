from __future__ import annotations
from typing import Any, Callable
from PySide6.QtCore import QObject, QRunnable, Qt, Signal
from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit, QMainWindow, QPushButton, QScrollArea, QTabWidget, QWidget


_STYLE = """
QMainWindow, QWidget { background: #f4f6f9; color: #263238; }
QMainWindow { background: #eef2f7; }
QTabWidget::pane { border: 1px solid #d6dee8; border-radius: 6px; background: #ffffff; }
QTabBar::tab {
    padding: 7px 14px; margin-right: 2px; border: 1px solid #d6dee8;
    border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px;
    background: #e8edf4; color: #455a64;
}
QTabBar::tab:selected { background: #ffffff; color: #0d47a1; font-weight: bold; }
QGroupBox {
    font-weight: bold; border: 1px solid #d6dee8; border-radius: 7px;
    margin-top: 10px; padding-top: 10px; background: #ffffff;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: #37474f; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit {
    min-height: 24px; padding: 2px 5px; border: 1px solid #b0bec5;
    border-radius: 4px; background: #ffffff;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #1565c0;
}
QPushButton {
    min-height: 24px; padding: 4px 10px; border: 1px solid #b0bec5;
    border-radius: 5px; background: #ffffff; color: #263238;
}
QPushButton:hover { background: #e3f2fd; border-color: #1565c0; }
QPushButton:disabled { background: #eceff1; color: #90a4ae; border-color: #cfd8dc; }
QPushButton#primaryAction {
    background: #1565c0; color: #ffffff; border: 1px solid #0d47a1;
    font-weight: bold;
}
QPushButton#primaryAction:hover { background: #1976d2; }
QPushButton#primaryAction:disabled { background: #b0bec5; color: #eceff1; }
QPushButton#dangerAction {
    background: #c62828; color: #ffffff; border: 1px solid #8e0000; font-weight: bold;
}
QPushButton#dangerAction:hover { background: #d32f2f; }
QPushButton#dangerAction:disabled { background: #b0bec5; color: #eceff1; }
QLabel { background: transparent; }
QScrollArea { background: transparent; border: none; }
"""


class _TaskSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self.fn = fn
        self.signals = _TaskSignals()

    @staticmethod
    def _emit(signal: Any, payload: Any) -> None:
        """后台线程里 emit 信号；窗口关闭过程中信号对象可能已被销毁。

        此时结果已经没有接收者，抛出 ``RuntimeError: Signal source has been
        deleted`` 只会污染 stderr 并可能中断线程，因此直接忽略。
        """
        try:
            signal.emit(payload)
        except RuntimeError:
            pass

    def run(self) -> None:  # noqa: D401 - QRunnable 回调
        try:
            result = self.fn()
        except Exception as exc:  # noqa: BLE001 - 全部转到 UI 线程报告
            try:
                message = f"{type(exc).__name__}: {exc}"
            except Exception:  # noqa: BLE001
                message = "未知异常"
            self._emit(self.signals.failed, message)
        else:
            self._emit(self.signals.done, result)


class _TaskReceiver(QObject):
    """每个后台任务一个 GUI 线程 QObject 接收器。

    Qt 的信号连接在「接收者对象的线程」执行；把接收器建在 GUI 线程并让
    后台线程 emit，回调就会排队到 GUI 线程，改界面绝对安全。
    """

    def __init__(self, parent: QObject, on_done, on_failed, drop) -> None:
        super().__init__(parent)
        self._on_done = on_done
        self._on_failed = on_failed
        self._drop = drop

    def handle_done(self, result: Any) -> None:
        self._drop()
        if self._on_done is not None:
            self._on_done(result)
        self.deleteLater()

    def handle_failed(self, message: str) -> None:
        self._drop()
        if self._on_failed is not None:
            self._on_failed(message)
        self.deleteLater()
