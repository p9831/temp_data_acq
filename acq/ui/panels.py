from __future__ import annotations
import json
from dataclasses import replace
from typing import Any
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QSpinBox, QVBoxLayout, QWidget
from ..models import CameraConfigSnapshot, CameraSettings, FocusState


_PANEL_STYLE = """
QGroupBox {
    font-weight: bold;
    border: 1px solid #c8c8c8;
    border-radius: 4px;
    margin-top: 8px;
    padding-top: 10px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
}
"""


_ERROR_STYLE = "color: #b71c1c; font-weight: bold;"


_OK_STYLE = "color: #1b5e20; font-weight: bold;"


_WARN_STYLE = "color: #e65100; font-weight: bold;"


_MUTED_STYLE = "color: #616161;"


_BANNER_STYLE = """
QLabel {
    background-color: #ffebee;
    border: 1px solid #e53935;
    border-radius: 4px;
    color: #b71c1c;
    font-weight: bold;
    padding: 6px;
}
"""


def _title(text: str) -> QLabel:
    label = QLabel(text)
    font = QFont()
    font.setBold(True)
    font.setPointSize(11)
    label.setFont(font)
    return label


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(_MUTED_STYLE)
    label.setWordWrap(True)
    return label


class ClothingPanel(QGroupBox):
    """本次着装勾选：分组、多层、明确「无」与「未填写」分开。

    勾选只改本地状态；点「应用本次着装」才交给 controller。采集中应用会追加一条
    带生效时间的新记录，旧记录保留。clo 不在采集阶段计算。
    """

    apply_requested = Signal(dict)
    clear_requested = Signal()
    selection_changed = Signal()

    def __init__(self, catalog: dict[str, Any], parent: QWidget | None = None, *, embedded: bool = False) -> None:
        super().__init__("本次着装（属于本次会话，可多层）", parent)
        self.setStyleSheet(_PANEL_STYLE)
        self._catalog: dict[str, Any] = {}
        self._buttons: dict[str, dict[str, Any]] = {}
        self._radio_groups: dict[str, QButtonGroup] = {}
        self._groups: dict[str, QGroupBox] = {}
        self._state_labels: dict[str, QLabel] = {}
        self._dirty = False
        self._applying = False
        self._feedback = QLabel("尚未保存本次着装；未填写的组会显式记录为未填写。")
        self._feedback.setWordWrap(True)
        self._feedback.setStyleSheet(_MUTED_STYLE)
        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(5)
        self._body_layout.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setSpacing(5)
        outer.addWidget(self._body, 1)
        save_row = QHBoxLayout()
        self.apply_button = QPushButton("应用本次着装")
        self.apply_button.setMinimumHeight(30)
        self.clear_button = QPushButton("全部清空为未填写")
        self.apply_button.clicked.connect(self._emit_apply)
        self.clear_button.clicked.connect(self._clear_all)
        save_row.addWidget(self.apply_button)
        save_row.addWidget(self.clear_button)
        outer.addLayout(save_row)
        outer.addWidget(self._feedback)
        if embedded:
            self.apply_button.hide()
            self._feedback.hide()
        self.set_catalog(catalog)

    # -------------------------------------------------------------- 构建
    @property
    def catalog_version(self) -> str:
        return str(self._catalog.get("version") or "")

    def set_catalog(self, catalog: dict[str, Any]) -> None:
        self._catalog = dict(catalog or {})
        self._buttons.clear()
        self._radio_groups.clear()
        self._groups.clear()
        self._state_labels.clear()
        while self._body_layout.count() > 1:
            item = self._body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for group in self._catalog.get("groups", []):
            if not isinstance(group, dict) or not group.get("group"):
                continue
            gid = str(group["group"])
            title = str(group.get("title") or gid)
            multi = bool(group.get("multi"))
            if group.get("type") == "text":
                box = QGroupBox(title)
                box_layout = QVBoxLayout(box)
                self.other_edit = QLineEdit()
                self.other_edit.setPlaceholderText("简短备注（如围巾、帽子、特殊衣物）")
                self.other_edit.setMaxLength(int(group.get("max_len") or 200))
                self.other_edit.textChanged.connect(self._mark_dirty)
                box_layout.addWidget(self.other_edit)
                self._groups[gid] = box
                self._body_layout.insertWidget(self._body_layout.count() - 1, box)
                continue
            box = QGroupBox(title)
            box_layout = QVBoxLayout(box)
            box_layout.setSpacing(2)
            state = QLabel("未填写")
            state.setStyleSheet("font-size: 10px; color: #9e9e9e;")
            box_layout.addWidget(state)
            self._state_labels[gid] = state
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(1)
            group_buttons: dict[str, Any] = {}
            radio_group = None if multi else QButtonGroup(box)
            for index, option in enumerate(group.get("options", [])):
                code = str(option.get("code"))
                label = str(option.get("label") or code)
                if multi:
                    widget = QCheckBox(label)
                    widget.toggled.connect(
                        lambda checked, g=gid, c=code: self._on_multi_toggled(g, c, checked))
                else:
                    widget = QRadioButton(label)
                    radio_group.addButton(widget)
                    widget.toggled.connect(
                        lambda checked, g=gid, c=code: checked and self._on_single_toggled(g, c))
                group_buttons[code] = widget
                grid.addWidget(widget, index // 2, index % 2)
            if radio_group is not None:
                self._radio_groups[gid] = radio_group
            box_layout.addLayout(grid)
            clear_group = QPushButton("清空本组（未填写）")
            clear_group.setFixedHeight(22)
            clear_group.setStyleSheet("font-size: 10px;")
            clear_group.clicked.connect(lambda _checked=False, g=gid: self._clear_group(g))
            box_layout.addWidget(clear_group, 0, Qt.AlignmentFlag.AlignLeft)
            self._buttons[gid] = group_buttons
            self._groups[gid] = box
            self._body_layout.insertWidget(self._body_layout.count() - 1, box)

    # -------------------------------------------------------------- 交互
    def _none_code(self, group: str) -> str | None:
        for group_def in self._catalog.get("groups", []):
            if str(group_def.get("group")) != group:
                continue
            for option in group_def.get("options", []):
                if option.get("explicit_none"):
                    return str(option.get("code"))
        return None

    def _is_multi(self, group: str) -> bool:
        for group_def in self._catalog.get("groups", []):
            if str(group_def.get("group")) == group:
                return bool(group_def.get("multi"))
        return False

    def _on_multi_toggled(self, group: str, code: str, checked: bool) -> None:
        if self._applying:
            return
        if checked:
            from ..clothing import clothing_conflicts

            definition = next(g for g in self._catalog["groups"] if g["group"] == group)
            for other in clothing_conflicts(definition, code):
                widget = self._buttons[group].get(other)
                if widget is not None and widget.isChecked():
                    blocked = widget.blockSignals(True)
                    widget.setChecked(False)
                    widget.blockSignals(blocked)
        self._refresh_group_state(group)
        self._mark_dirty()

    def _on_single_toggled(self, group: str, _code: str) -> None:
        if self._applying:
            return
        self._refresh_group_state(group)
        self._mark_dirty()

    def _apply_group_selection(self, group: str, codes: set[str]) -> None:
        """可靠地设置某组选择；单选组必须临时解除互斥才能清空。"""
        widgets = self._buttons.get(group, {})
        radio_group = self._radio_groups.get(group)
        if radio_group is not None:
            radio_group.setExclusive(False)
        try:
            for code, widget in widgets.items():
                blocked = widget.blockSignals(True)
                widget.setChecked(code in codes)
                widget.blockSignals(blocked)
        finally:
            if radio_group is not None:
                radio_group.setExclusive(True)

    def _clear_group(self, group: str) -> None:
        self._applying = True
        try:
            self._apply_group_selection(group, set())
        finally:
            self._applying = False
        self._refresh_group_state(group)
        self._mark_dirty()

    def _clear_all(self) -> None:
        self.reset_selection(mark_dirty=True)
        self._feedback.setStyleSheet(_WARN_STYLE)
        self._feedback.setText("本地已清空；点「应用本次着装」写入一条「未填写」记录。")
        self.selection_changed.emit()

    def reset_selection(self, *, mark_dirty: bool = False,
                        message: str | None = None) -> None:
        """清空本地勾选。换人/会话结束后调用，避免把上一位着装带给下一位。"""
        self._applying = True
        try:
            for group in self._buttons:
                self._apply_group_selection(group, set())
            if hasattr(self, "other_edit"):
                blocked = self.other_edit.blockSignals(True)
                self.other_edit.clear()
                self.other_edit.blockSignals(blocked)
        finally:
            self._applying = False
        for group in self._buttons:
            self._refresh_group_state(group)
        self._dirty = bool(mark_dirty)
        if message is not None:
            self._feedback.setStyleSheet(_WARN_STYLE if mark_dirty else _MUTED_STYLE)
            self._feedback.setText(message)

    def _refresh_group_state(self, group: str) -> None:
        checked = [code for code, widget in self._buttons.get(group, {}).items()
                   if widget.isChecked()]
        label = self._state_labels.get(group)
        if label is None:
            return
        if not checked:
            label.setText("未填写")
            label.setStyleSheet("font-size: 10px; color: #9e9e9e;")
        elif self._none_code(group) in checked:
            label.setText("明确无")
            label.setStyleSheet("font-size: 10px; color: #e65100; font-weight: bold;")
        else:
            label.setText(f"已选择 {len(checked)} 项")
            label.setStyleSheet("font-size: 10px; color: #1b5e20; font-weight: bold;")

    def _mark_dirty(self) -> None:
        if self._applying:
            return
        self._dirty = True
        self._feedback.setStyleSheet(_WARN_STYLE)
        self._feedback.setText("着装已修改但尚未应用；采集中应用会记录生效时间。")
        self.selection_changed.emit()

    def set_group_selection(self, group: str, codes: set[str]) -> None:
        self._apply_group_selection(group, codes)
        self._refresh_group_state(group)
        self._mark_dirty()

    @property
    def dirty(self) -> bool:
        return bool(self._dirty)

    def selection(self) -> dict[str, list[str]]:
        return {
            group: [code for code, widget in widgets.items() if widget.isChecked()]
            for group, widgets in self._buttons.items()
        }

    def other_note(self) -> str:
        return self.other_edit.text().strip() if hasattr(self, "other_edit") else ""

    def payload(self) -> dict[str, Any]:
        return {"groups": self.selection(), "other_note": self.other_note() or None}

    def _emit_apply(self) -> None:
        self.apply_requested.emit(self.payload())

    # -------------------------------------------------------------- 状态
    def apply_snapshot(self, snapshot: dict[str, Any] | None, *, force: bool = False) -> None:
        if not isinstance(snapshot, dict):
            return
        if self._dirty and not force:
            return
        self._applying = True
        try:
            groups = snapshot.get("groups") or {}
            for group in self._buttons:
                codes = set((groups.get(group) or {}).get("codes") or [])
                self._apply_group_selection(group, codes)
                self._refresh_group_state(group)
            if hasattr(self, "other_edit"):
                note = snapshot.get("other_note") or ""
                blocked = self.other_edit.blockSignals(True)
                self.other_edit.setText(str(note))
                self.other_edit.blockSignals(blocked)
        finally:
            self._applying = False
        self._dirty = False
        record_id = snapshot.get("record_id") or "尚未保存"
        summary = snapshot.get("summary") or "未填写"
        self._feedback.setStyleSheet(_OK_STYLE)
        self._feedback.setText(
            f"当前着装记录：{record_id}；{summary}"
            + (f"（清单 {snapshot.get('catalog_version')}）"
               if snapshot.get("catalog_version") else "")
        )

    def set_feedback(self, state: str, text: str) -> None:
        styles = {"ok": _OK_STYLE, "failed": _ERROR_STYLE, "info": "color: #1565c0;",
                  "warn": _WARN_STYLE}
        self._feedback.setStyleSheet(styles.get(state, _MUTED_STYLE))
        self._feedback.setText(text)

    def set_controls_enabled(self, enabled: bool) -> None:
        self.apply_button.setEnabled(enabled)
        self.clear_button.setEnabled(enabled)
        for group in self._groups.values():
            group.setEnabled(enabled)
        if hasattr(self, "other_edit"):
            self.other_edit.setEnabled(enabled)


_PALETTE_NAMES: tuple[tuple[int, str], ...] = (
    (0, "白热"), (1, "黑热"), (2, "彩虹"), (3, "彩虹HC"), (4, "铁红"),
)


class CameraPanel(QGroupBox):
    """相机读回值、测温参数变更、重新标定与聚焦操作。"""

    read_requested = Signal()
    apply_requested = Signal(object)          # CameraSettings
    recalibrate_requested = Signal()
    focus_requested = Signal(str, dict)       # action: lock/nudge/preset；kwargs

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("⑥ 相机设置 / 标定 / 对焦", parent)
        self.setStyleSheet(_PANEL_STYLE)
        self._snapshot: CameraConfigSnapshot | None = None
        self._connected = False

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        self.calibration_warning = QLabel("")
        self.calibration_warning.setObjectName("calibrationWarningLabel")
        self.calibration_warning.setStyleSheet(_BANNER_STYLE)
        self.calibration_warning.setWordWrap(True)
        self.calibration_warning.setVisible(False)
        layout.addWidget(self.calibration_warning)

        # 读回值（不可编辑）
        readback = QFormLayout()
        readback.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.palette_label = QLabel("—")
        self.agc_label = QLabel("—")
        self.stretch_label = QLabel("—")
        self.osd_label = QLabel("—")
        self.config_id_label = QLabel("—")
        self.config_id_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.captured_label = QLabel("—")
        self.calibration_label = QLabel("—")
        self.lens_label = QLabel("—")
        self.fingerprint_label = QLabel("—")
        self.fingerprint_label.setWordWrap(True)
        self.fingerprint_label.setStyleSheet("font-size: 10px; color: #616161;")
        self.warnings_label = QLabel("")
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setStyleSheet(_WARN_STYLE)
        self.warnings_label.setVisible(False)
        readback.addRow("伪彩:", self.palette_label)
        readback.addRow("AGC:", self.agc_label)
        readback.addRow("显示温宽:", self.stretch_label)
        readback.addRow("OSD 叠字:", self.osd_label)
        readback.addRow("配置 ID:", self.config_id_label)
        readback.addRow("读回时间:", self.captured_label)
        readback.addRow("标定状态:", self.calibration_label)
        readback.addRow("镜头焦距:", self.lens_label)
        readback.addRow("测温指纹:", self.fingerprint_label)
        layout.addLayout(readback)
        layout.addWidget(self.warnings_label)

        # 显示侧设置（伪彩 / AGC / 显示温宽）；与测温量程、测温参数相互独立
        display_box = QGroupBox("显示设置（伪彩 / AGC / 显示温宽）")
        display_form = QFormLayout(display_box)
        display_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.agc_combo = QComboBox()
        self.agc_combo.setObjectName("agcModeCombo")
        for text, code in (("手动 (manual)", "manual"), ("自动 0 (auto0)", "auto0"),
                           ("自动 1 (auto1)", "auto1")):
            self.agc_combo.addItem(text)
            self.agc_combo.setItemData(self.agc_combo.count() - 1, code,
                                       Qt.ItemDataRole.UserRole)
        self.agc_combo.setToolTip("显示侧 AGC；亮度/对比度只在手动 AGC 模式下有意义")
        self.palette_combo = QComboBox()
        self.palette_combo.setObjectName("paletteCombo")
        for code, name in _PALETTE_NAMES:
            self.palette_combo.addItem(f"{name}（{code}）")
            self.palette_combo.setItemData(self.palette_combo.count() - 1, code,
                                           Qt.ItemDataRole.UserRole)
        self.stretch_auto_check = QCheckBox("自动显示温宽（推荐）")
        self.stretch_auto_check.setObjectName("stretchAutoCheck")
        self.stretch_auto_check.toggled.connect(self._on_stretch_auto_toggled)
        self.stretch_low_spin = _double_spin(-40.0, 300.0, 0.5, 1)
        self.stretch_high_spin = _double_spin(-40.0, 300.0, 0.5, 1)
        display_form.addRow("AGC 模式:", self.agc_combo)
        display_form.addRow("伪彩:", self.palette_combo)
        display_form.addRow("显示温宽:", self.stretch_auto_check)
        display_form.addRow("温宽下限 °C:", self.stretch_low_spin)
        display_form.addRow("温宽上限 °C:", self.stretch_high_spin)
        layout.addWidget(display_box)
        layout.addWidget(_muted(
            "显示侧推荐：自动 AGC + 自动显示温宽；亮度/对比度只在手动 AGC 模式下有意义，"
            "不虚构独立的自动开关。显示温宽只影响伪彩映射，不改变测温量程；"
            "测温量程与测温参数在下方独立设置。"
        ))

        # 可编辑测温参数（与显示设置分开；测温参数变化会使旧标定失效）
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.emissivity_spin = _double_spin(0.01, 1.0, 0.0001, 4)
        self.transmittance_spin = _double_spin(0.01, 1.0, 0.0001, 4)
        self.reflected_spin = _double_spin(-40.0, 300.0, 0.0001, 4)
        self.ambient_spin = _double_spin(-40.0, 300.0, 0.0001, 4)
        self.distance_spin = _double_spin(0.01, 100.0, 0.001, 4)
        self.range_spin = QSpinBox()
        self.range_spin.setRange(0, 10)
        self.range_spin.setToolTip("0 = 0–50°C 量程；切换量程会使旧标定失效，需重新标定")
        self._measurement_edited = False
        self._loading_snapshot = False
        for _spin in (self.emissivity_spin, self.transmittance_spin,
                      self.reflected_spin, self.ambient_spin,
                      self.distance_spin, self.range_spin):
            _spin.valueChanged.connect(self._on_measurement_value_changed)
        form.addRow("发射率:", self.emissivity_spin)
        form.addRow("透过率:", self.transmittance_spin)
        form.addRow("反射温度 °C:", self.reflected_spin)
        form.addRow("大气/环境温度 °C:", self.ambient_spin)
        form.addRow("测量距离 m:", self.distance_spin)
        form.addRow("测温量程:", self.range_spin)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.read_button = QPushButton("读取相机配置")
        self.apply_button = QPushButton("应用测温参数")
        self.recalibrate_button = QPushButton("重新标定")
        self.read_button.clicked.connect(self.read_requested.emit)
        self.apply_button.clicked.connect(self._emit_apply)
        self.recalibrate_button.clicked.connect(self.recalibrate_requested.emit)
        row.addWidget(self.read_button)
        row.addWidget(self.apply_button)
        row.addWidget(self.recalibrate_button)
        layout.addLayout(row)
        self.feedback_label = QLabel("尚未读取相机配置")
        self.feedback_label.setWordWrap(True)
        layout.addWidget(self.feedback_label)
        layout.addWidget(_muted(
            "修改发射率/距离/反射温度/环境温度/透过率/量程后，相机旧标定失效，"
            "程序会暂停有效温度样本，必须重新标定并验证后才能继续正式采集。"
            "OSD 叠字必须关闭：保存图不得带任何烧录文字。"
        ))

        # 聚焦
        focus_box = QGroupBox("对焦 / 焦距")
        focus_layout = QVBoxLayout(focus_box)
        self.focus_label = QLabel("聚焦位置：—")
        self.focus_label.setStyleSheet("font-weight: bold;")
        focus_layout.addWidget(self.focus_label)
        focus_row = QHBoxLayout()
        self.auto_focus_button = QPushButton("自动聚焦")
        self.auto_focus_button.setToolTip(
            "先把目标放到预览中，再点此按钮。相机执行一次对焦，程序等待电机稳定后"
            "停止电机并读回位置。"
        )
        self.lock_button = QPushButton("固定对焦（停止电机）")
        self.nudge_up_button = QPushButton("微调 +")
        self.nudge_down_button = QPushButton("微调 −")
        self.auto_focus_button.clicked.connect(
            lambda: self.focus_requested.emit("auto", {}))
        self.lock_button.clicked.connect(
            lambda: self.focus_requested.emit("lock", {}))
        self.nudge_up_button.clicked.connect(
            lambda: self.focus_requested.emit("nudge", {"shottype": 2, "adjusttype": 1}))
        self.nudge_down_button.clicked.connect(
            lambda: self.focus_requested.emit("nudge", {"shottype": 1, "adjusttype": 1}))
        focus_row.addWidget(self.nudge_up_button)
        focus_row.addWidget(self.auto_focus_button)
        focus_row.addWidget(self.nudge_down_button)
        focus_row.addWidget(self.lock_button)
        focus_layout.addLayout(focus_row)
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("预置位:"))
        for number in (1, 2, 3):
            button = QPushButton(f"预置位 {number}")
            button.clicked.connect(
                lambda _checked=False, n=number: self.focus_requested.emit(
                    "preset", {"num": n}))
            preset_row.addWidget(button)
        focus_layout.addLayout(preset_row)
        self.focus_note_label = QLabel(
            "把受试者放到预览中，点「自动聚焦」，确认清晰后开始采集。"
            "对焦完成时程序会停止电机，采集时记录实际读回的对焦位置。"
        )
        self.focus_note_label.setWordWrap(True)
        self.focus_note_label.setStyleSheet("font-size: 10px; color: #e65100;")
        focus_layout.addWidget(self.focus_note_label)
        layout.addWidget(focus_box)
        layout.addStretch(1)
        self.set_connected(False)

    # -------------------------------------------------------------- 读回
    @property
    def snapshot(self) -> CameraConfigSnapshot | None:
        return self._snapshot

    @property
    def calibration_warning_visible(self) -> bool:
        """注意用 isHidden 判断「是否被程序显示」；父控件在隐藏 tab 中时 isVisible() 恒 False。"""
        return not self.calibration_warning.isHidden()

    def set_snapshot(self, snapshot: CameraConfigSnapshot | None, *, keep_edits: bool = False) -> None:
        self._snapshot = snapshot
        if snapshot is None:
            self.feedback_label.setStyleSheet(_MUTED_STYLE)
            self.feedback_label.setText("尚未读取相机配置")
            return
        self._fill_display(snapshot)
        if not keep_edits:
            self._loading_snapshot = True
            try:
                index = self.agc_combo.findData(snapshot.agc_mode, Qt.ItemDataRole.UserRole)
                self.agc_combo.setCurrentIndex(index if index >= 0 else 0)
                palette_index = self.palette_combo.findData(int(snapshot.palette),
                                                            Qt.ItemDataRole.UserRole)
                self.palette_combo.setCurrentIndex(palette_index if palette_index >= 0 else 0)
                self.stretch_low_spin.setValue(float(snapshot.stretch_low_c))
                self.stretch_high_spin.setValue(float(snapshot.stretch_high_c))
                self.stretch_auto_check.setChecked(bool(snapshot.stretch_auto))
                self._on_stretch_auto_toggled(bool(snapshot.stretch_auto))
                self.emissivity_spin.setValue(float(snapshot.emissivity))
                self.transmittance_spin.setValue(float(snapshot.transmittance))
                self.reflected_spin.setValue(float(snapshot.reflected_temp_c))
                self.ambient_spin.setValue(float(snapshot.ambient_temp_c))
                self.distance_spin.setValue(float(snapshot.distance_m))
                self.range_spin.setValue(int(snapshot.temperature_range))
                self._measurement_edited = False
            finally:
                self._loading_snapshot = False
        self.feedback_label.setStyleSheet(_OK_STYLE)
        self.feedback_label.setText(
            f"已读回相机配置（{snapshot.config_id or '未分配 ID'}）。"
            "如需修改测温参数，改完后点「应用测温参数」。"
        )

    def _fill_display(self, snapshot: CameraConfigSnapshot) -> None:
        self.palette_label.setText(
            f"{snapshot.palette_name or '—'}（palette={snapshot.palette}）")
        self.agc_label.setText(
            f"{snapshot.agc_mode}，亮度 {snapshot.brightness}，对比度 {snapshot.contrast}")
        self.stretch_label.setText(
            f"{'自动' if snapshot.stretch_auto else '手动'} "
            f"{snapshot.stretch_low_c:g} – {snapshot.stretch_high_c:g} °C")
        self.osd_label.setText("已关闭（正确）" if not snapshot.osd_enabled else "已开启（错误！保存图会带叠字）")
        self.osd_label.setStyleSheet("" if not snapshot.osd_enabled else _ERROR_STYLE)
        self.config_id_label.setText(snapshot.config_id or "—（尚未分配）")
        self.captured_label.setText(snapshot.captured_at_wall_iso or "—")
        self.lens_label.setText(
            f"{snapshot.lens_focal_length_mm:g} mm" if snapshot.lens_focal_length_mm else "未读取")
        fingerprint = snapshot.fingerprint or snapshot.measurement_fingerprint()
        self.fingerprint_label.setText(json.dumps(fingerprint, ensure_ascii=False, sort_keys=True))
        if snapshot.warnings:
            self.warnings_label.setText("读回警告：" + "；".join(str(w) for w in snapshot.warnings))
            self.warnings_label.setVisible(True)
        else:
            self.warnings_label.setText("")
            self.warnings_label.setVisible(False)
        self._set_focus(snapshot.focus)


    def _set_focus(self, focus: FocusState | None) -> None:
        if focus is None:
            self.focus_label.setText("聚焦位置：—")
            return
        position = focus.motor_position if focus.motor_position is not None else "未知"
        state = "已锁定" if focus.locked else "未锁定"
        text = f"聚焦位置：{position}（{state}）"
        if focus.locked_at_iso:
            text += f" 锁定于 {focus.locked_at_iso}"
        self.focus_label.setText(text)
        self.focus_label.setStyleSheet("font-weight: bold;")

    def set_focus_state(self, focus: FocusState | None) -> None:
        self._set_focus(focus)

    # -------------------------------------------------------------- 操作
    def current_settings(self) -> CameraSettings | None:
        if self._snapshot is None:
            return None
        base = CameraSettings.from_snapshot(self._snapshot)
        agc_mode = self.agc_combo.currentData(Qt.ItemDataRole.UserRole) or base.agc_mode
        palette = self.palette_combo.currentData(Qt.ItemDataRole.UserRole)
        try:
            palette_value = int(palette) if palette is not None else int(base.palette)
        except (TypeError, ValueError):
            palette_value = int(base.palette)
        if getattr(self, "_measurement_edited", False):
            measurement = dict(
                emissivity=float(self.emissivity_spin.value()),
                transmittance=float(self.transmittance_spin.value()),
                reflected_temp_c=float(self.reflected_spin.value()),
                ambient_temp_c=float(self.ambient_spin.value()),
                distance_m=float(self.distance_spin.value()),
                temperature_range=int(self.range_spin.value()),
            )
        else:
            # 只改显示设置时，保持设备读回值精度，不让 spinbox 量化污染测温参数。
            measurement = dict(
                emissivity=float(base.emissivity),
                transmittance=float(base.transmittance),
                reflected_temp_c=float(base.reflected_temp_c),
                ambient_temp_c=float(base.ambient_temp_c),
                distance_m=float(base.distance_m),
                temperature_range=int(base.temperature_range),
            )
        return replace(
            base,
            agc_mode=str(agc_mode),
            palette=palette_value,
            stretch_low_c=float(self.stretch_low_spin.value()),
            stretch_high_c=float(self.stretch_high_spin.value()),
            stretch_auto=bool(self.stretch_auto_check.isChecked()),
            osd_enabled=False,
            **measurement,
        )

    def _on_measurement_value_changed(self, _value: Any) -> None:
        if not getattr(self, "_loading_snapshot", False):
            self._measurement_edited = True

    def _on_stretch_auto_toggled(self, checked: bool) -> None:
        """自动显示温宽时仍保留手动值（作为读回参考），但不允许现场误调。"""
        self.stretch_low_spin.setEnabled(not checked)
        self.stretch_high_spin.setEnabled(not checked)

    def _emit_apply(self) -> None:
        settings = self.current_settings()
        if settings is None:
            self.feedback_label.setStyleSheet(_ERROR_STYLE)
            self.feedback_label.setText("请先读取相机配置，再修改并应用测温参数。")
            return
        errors = settings.validate()
        if errors:
            self.feedback_label.setStyleSheet(_ERROR_STYLE)
            self.feedback_label.setText("参数无效：" + "；".join(errors))
            return
        self.apply_requested.emit(settings)

    def set_calibration_invalid(self, reason: str = "") -> None:
        text = (
            "⚠ 当前没有可用的温度标定，温度样本已暂停。\n"
            "保持画面稳定后点击「重新标定」，通过后再采集。"
        )
        if reason:
            text += f"\n原因：{reason}"
        self.calibration_warning.setText(text)
        self.calibration_warning.setVisible(True)
        self.feedback_label.setStyleSheet(_ERROR_STYLE)
        self.feedback_label.setText(reason or "温度标定未通过，需重新标定。")

    def clear_calibration_warning(self) -> None:
        self.calibration_warning.setVisible(False)
        self.calibration_warning.setText("")

    def set_calibration_result(self, calibration: Any) -> None:
        self.clear_calibration_warning()
        version = getattr(calibration, "version", "—")
        mae = getattr(calibration, "residual_mae", None)
        text = f"标定完成：version={version}"
        if mae is not None:
            text += f"，区域残差 MAE≈{mae:.3f}°C"
        self.feedback_label.setStyleSheet(_OK_STYLE)
        self.feedback_label.setText(text)
        self.calibration_label.setText(text)
        self.calibration_label.setStyleSheet(_OK_STYLE)

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        for widget in (self.read_button, self.apply_button, self.recalibrate_button,
                       self.auto_focus_button, self.lock_button,
                       self.nudge_up_button, self.nudge_down_button,
                       self.agc_combo, self.palette_combo, self.stretch_auto_check,
                       self.stretch_low_spin, self.stretch_high_spin):
            widget.setEnabled(self._connected)
        self._on_stretch_auto_toggled(self.stretch_auto_check.isChecked())
        for button in self.findChildren(QPushButton):
            if button.text().startswith("预置位"):
                button.setEnabled(self._connected)
        if not connected:
            self.feedback_label.setStyleSheet(_MUTED_STYLE)
            self.feedback_label.setText("相机未连接：连接后可读回实际配置。")

    def set_busy(self, busy: bool) -> None:
        for widget in (self.read_button, self.apply_button, self.recalibrate_button):
            widget.setEnabled(not busy and self._connected)


def _double_spin(low: float, high: float, step: float, decimals: int) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setDecimals(decimals)
    spin.setKeyboardTracking(False)
    return spin
