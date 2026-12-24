"""冬季 P1 的紧凑资料页。详细着装与快捷按钮共用同一份勾选状态。"""

from __future__ import annotations

import uuid

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDateTimeEdit, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QRadioButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import p1
from ..clothing import clothing_conflicts, p1_clothing_catalog
from ..models import SEX_OPTIONS, bmi_value
from ..util import wall_iso
from .panels import ClothingPanel

THERMAL_CODES = {"thermal_top", "thermal_bottom", "no_thermal_layer"}
BROAD_CLOTHING = {
    "short_sleeve_unspecified": {"short_sleeve_unspecified", "tshirt", "short_shirt"},
    "skirt_unspecified": {"skirt_unspecified", "thin_skirt", "thick_skirt"},
}


class P1DetailsPanel(QWidget):
    def __init__(self, base_catalog: dict, *, quick_footwear: bool = False, ordered_profile: bool = False) -> None:
        super().__init__()
        self.ordered_profile = ordered_profile
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        catalog = p1_clothing_catalog(base_catalog)
        self.groups = {group["group"]: group for group in catalog["groups"]}
        self.measurement_id: str | None = None
        self.reading_time_iso: str | None = None
        self.origin: dict | None = None
        self.offered_reading: dict | None = None
        self.saved_measurement_id: str | None = None
        self.profile_source_session_id: str | None = None
        self._last_entry: tuple[dict, str] | None = None
        self._recent_setups: dict[str, dict] = {}

        self.setup = QGroupBox("采集布置（本次连续采集共用）")
        setup_layout = QGridLayout(self.setup)
        setup_layout.setContentsMargins(8, 6, 8, 6)
        self.location = QComboBox()
        self.location.setEditable(True)
        self.location.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.location.lineEdit().setPlaceholderText("例如：第一食堂一楼")
        self.location.setAccessibleName("采集地点")
        self.distance = QLineEdit("2.0")
        self.distance.setAccessibleName("拍摄距离（m）")
        self.distance.setToolTip("记录实际布置距离。相机测温参数在「相机与日志」单独设置。")
        self._field(setup_layout, 0, "采集地点", self.location)
        self._field(setup_layout, 1, "拍摄距离（m）", self.distance)
        setup_layout.setColumnStretch(1, 3)
        self.location.activated.connect(self._select_location_history)
        layout.addWidget(self.setup)

        environment = QGroupBox("环境实测")
        env_layout = QVBoxLayout(environment)
        env_layout.setContentsMargins(8, 7, 8, 7)
        env_layout.setSpacing(4)
        fields = QGridLayout()
        self.environment_fields = {}
        for index, (key, label, unit) in enumerate((
            ("air_temp_c", "空气温度", "℃"), ("rh_pct", "相对湿度", "%"),
            ("globe_temp_c", "黑球温度", "℃"), ("wind_speed_ms", "风速", "m/s"),
        )):
            edit = QLineEdit()
            edit.setPlaceholderText(unit)
            edit.setAccessibleName(f"{label} {unit}")
            self.environment_fields[key] = edit
            self._field(fields, index, f"{label} {unit}", edit)
            edit.textChanged.connect(self._environment_edited)
        env_layout.addLayout(fields)
        self.env_time_label = self._status_label()
        self.env_time_label.setText("输入读数时自动记录时间")
        actions = QHBoxLayout()
        actions.addWidget(self.env_time_label, 1)
        self.new_measurement = QPushButton("重新测量")
        self.find_reading = QPushButton("查找最近实测")
        self.confirm_reading = QPushButton("确认引用")
        self.confirm_reading.hide()
        self.new_measurement.clicked.connect(self.clear_environment)
        self.confirm_reading.clicked.connect(self._accept_reading)
        for button in (self.new_measurement, self.find_reading, self.confirm_reading):
            actions.addWidget(button)
        env_layout.addLayout(actions)
        layout.addWidget(environment)

        profile = QGroupBox("受试者基本资料")
        profile_layout = QVBoxLayout(profile)
        profile_layout.setContentsMargins(8, 7, 8, 7)
        profile_layout.setSpacing(4)
        fields = QGridLayout()
        self.age, self.height, self.weight = QLineEdit(), QLineEdit(), QLineEdit()
        self._profile_entries = (("age", "年龄", self.age, int), ("height_cm", "身高", self.height, float),
                                 ("weight_kg", "体重", self.weight, float))
        self.sex = QComboBox()
        if self.ordered_profile:
            self.sex.addItem("请选择", "unset")
        self.sex.addItem("缺答" if self.ordered_profile else "不详", None)
        for code, label in SEX_OPTIONS:
            self.sex.addItem(label, code)
        for index, (label, edit) in enumerate((("年龄", self.age), ("性别", self.sex),
                                               ("身高 cm", self.height), ("体重 kg", self.weight))):
            edit.setAccessibleName(label)
            self._field(fields, index, label, edit)
        self.bmi = QLabel("BMI  —")
        self.bmi.setAccessibleName("BMI（自动计算）")
        fields.addWidget(self.bmi, 1, 4, Qt.AlignmentFlag.AlignRight)
        if self.ordered_profile:
            missing = QPushButton("空项记缺答")
            missing.clicked.connect(self._mark_profile_missing)
            fields.addWidget(missing, 0, 4)
        profile_layout.addLayout(fields)
        self.load_profile = QPushButton("读取原会话资料")
        self.load_profile.hide()
        self.height.textChanged.connect(self._update_bmi)
        self.weight.textChanged.connect(self._update_bmi)
        profile_layout.addWidget(self.load_profile, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(profile)

        stay = QFormLayout()
        stay.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        options = QHBoxLayout()
        title = QLabel("已在建筑内停留时长")
        title.setToolTip("最近一次从室外进入当前建筑至问卷对应时刻。楼内换房间不重新计时。")
        self.stay_group = QButtonGroup(self)
        self.stay_buttons = {}
        for code, (label, interval) in p1.BUILDING_STAY.items():
            button = QRadioButton(label)
            button.setToolTip(f"分钟区间 {interval}" if interval else title.toolTip())
            self.stay_group.addButton(button)
            self.stay_buttons[code] = button
            options.addWidget(button)
        options.addStretch()
        self.stay_buttons["unknown"].setChecked(True)
        stay.addRow(title, options)
        layout.addLayout(stay)

        clothes = QGroupBox("本次着装 · 可多层")
        clothes_layout = QGridLayout(clothes)
        clothes_layout.setContentsMargins(8, 7, 8, 7)
        clothes_layout.setHorizontalSpacing(4)
        clothes_layout.setVerticalSpacing(4)
        outer_none = next((option["code"] for option in self.groups["outer"]["options"]
                           if option.get("explicit_none")), "none")
        self.quick = {}
        rows = (
            ("base_layer", "保暖层", [("无保暖衣", ("no_thermal_layer",)), ("保暖上衣", ("thermal_top",)),
                                   ("秋裤", ("thermal_bottom",)), ("两者都有", ("thermal_top", "thermal_bottom"))]),
            ("top", "上衣", [("短袖", ("short_sleeve_unspecified",)), ("长袖衬衫", ("long_shirt",)),
                            ("卫衣", ("hoodie",)), ("薄毛衣", ("thin_sweater",)), ("厚毛衣", ("thick_sweater",))]),
            ("outer", "外套", [("无", (outer_none,)), ("薄外套", ("thin_coat",)),
                              ("厚外套", ("thick_coat",)), ("羽绒服", ("down_jacket",))]),
            ("bottom", "下装", [("薄长裤", ("thin_pants",)), ("普通长裤", ("regular_pants",)),
                               ("厚长裤", ("thick_pants",)), ("裙装", ("skirt_unspecified",))]),
        )
        if quick_footwear:
            for group, label in (("shoes", "鞋"), ("socks", "袜")):
                options = self.groups.get(group, {}).get("options", ())
                items = [(item["label"], (item["code"],)) for item in options]
                rows += tuple((group, label if start == 0 else "", items[start:start + 5])
                              for start in range(0, len(items), 5))
        for row, (group, label, items) in enumerate(rows):
            clothes_layout.addWidget(QLabel(label), row, 0)
            for col, (text, codes) in enumerate(items, 1):
                button = QPushButton(text)
                button.setCheckable(True)
                button.setProperty("p1Choice", True)
                button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                button.setAccessibleName(f"{label} {text}")
                button.clicked.connect(lambda checked, gid=group, opts=codes: self._toggle(gid, opts, checked))
                clothes_layout.addWidget(button, row, col)
                self.quick[group, codes] = button
        for col in range(1, 6):
            clothes_layout.setColumnStretch(col, 1)
        clothes.setStyleSheet(
            'QPushButton[p1Choice="true"] { min-height: 22px; padding: 2px 4px; }'
            'QPushButton[p1Choice="true"]:checked { background: #d9ebff; color: #134e82; border-color: #2878b5; }')
        layout.addWidget(clothes)

        self.clothing = ClothingPanel(catalog, embedded=True)
        self.clothing.setTitle("详细着装清单")
        self.clothing.selection_changed.connect(self._sync_clothing_buttons)
        advanced = QWidget()
        advanced_layout = QGridLayout(advanced)
        self.clock_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.clock_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.clock_edit.setCalendarPopup(True)
        self.clock_edit.dateTimeChanged.connect(self._correct_reading_time)
        self.instrument_edit = QLineEdit()
        self.instrument_edit.setPlaceholderText("同一站点可沿用")
        self.operator_note = QLineEdit()
        for i, (label, edit) in enumerate((("读表时刻", self.clock_edit),
                                           ("仪表说明", self.instrument_edit), ("测量备注", self.operator_note))):
            advanced_layout.addWidget(QLabel(label), i, 0)
            advanced_layout.addWidget(edit, i, 1)
        self.special_note = QLineEdit()
        self.special_note.setPlaceholderText("特殊情况，可留空")
        footer = QHBoxLayout()
        self.folds = []
        for title, content in (("环境高级", advanced), ("特殊情况备注", self.special_note),
                               ("详细着装", self.clothing)):
            toggle = QPushButton(title)
            toggle.setCheckable(True)
            toggle.toggled.connect(content.setVisible)
            content.hide()
            self.folds.append(toggle)
            footer.addWidget(toggle)
        self.save = QPushButton("保存本次资料")
        self.save.setObjectName("primaryAction")
        footer.addWidget(self.save, 1)
        layout.addLayout(footer)
        for content in (advanced, self.special_note, self.clothing):
            layout.addWidget(content)
        self.feedback = self._status_label()
        layout.addWidget(self.feedback)
        QWidget.setTabOrder(self.location, self.distance)
        QWidget.setTabOrder(self.distance, next(iter(self.environment_fields.values())))
        QWidget.setTabOrder(self.weight, self.stay_buttons["lt_5"])
        numbers = list(self.environment_fields.values())
        for first, second in zip(numbers, numbers[1:] + [self.age]):
            QWidget.setTabOrder(first, second)
        for first, second in zip((self.age, self.sex, self.height), (self.sex, self.height, self.weight)):
            QWidget.setTabOrder(first, second)

    @staticmethod
    def _field(grid, index, label, widget) -> None:
        row, column = divmod(index, 2)
        caption = QLabel(label)
        caption.setBuddy(widget)
        grid.addWidget(caption, row, column * 2)
        grid.addWidget(widget, row, column * 2 + 1)
        grid.setColumnStretch(column * 2 + 1, 1)

    @staticmethod
    def _status_label() -> QLabel:
        label = QLabel()
        label.setWordWrap(True)
        return label

    def set_location_history(self, setups: list[dict], *, restore_default: bool = False) -> None:
        current = self.location.currentText()
        self._recent_setups = {item["location"]: item for item in setups}
        blocked = self.location.blockSignals(True)
        self.location.clear()
        self.location.addItems(self._recent_setups)
        index = self.location.findText(current)
        self.location.setCurrentIndex(index)
        if index < 0:
            self.location.setEditText(current)
        self.location.blockSignals(blocked)
        if restore_default and not current.strip() and setups:
            first = setups[0]
            self.location.setCurrentIndex(0)
            self.distance.setText(str(first["distance_m"]))

    def remember_location(self) -> None:
        location = self.location.currentText().strip()
        current = {"location": location, "distance_m": p1.finite(self.distance.text())}
        self.set_location_history([current, *(item for name, item in self._recent_setups.items() if name != location)])

    def _select_location_history(self, index: int) -> None:
        item = self._recent_setups.get(self.location.itemText(index))
        if item:
            self.distance.setText(str(item["distance_m"]))

    def _update_bmi(self) -> None:
        height, weight = p1.finite(self.height.text()), p1.finite(self.weight.text())
        value = bmi_value(height, weight) if weight is not None and weight > 0 else None
        self.bmi.setText(f"BMI  {value:.1f}" if value is not None else "BMI  —")

    def _toggle(self, gid: str, codes: tuple[str, ...], checked: bool) -> None:
        selected = set(self.clothing.selection()[gid])
        if gid == "base_layer":
            selected -= THERMAL_CODES
        if checked:
            for code in codes:
                selected -= clothing_conflicts(self.groups[gid], code)
            selected.update(codes)
        else:
            selected -= BROAD_CLOTHING.get(codes[0], set(codes))
        self.clothing.set_group_selection(gid, selected)

    def _sync_clothing_buttons(self) -> None:
        groups = self.clothing.selection()
        for (gid, codes), button in self.quick.items():
            selected = set(groups[gid])
            if gid == "base_layer":
                checked = set(codes) == selected & THERMAL_CODES
            elif codes[0] in BROAD_CLOTHING:
                checked = bool(selected & BROAD_CLOTHING[codes[0]])
            else:
                checked = set(codes) <= selected
            button.setChecked(checked)

    def _stamp(self, value: str) -> None:
        self.reading_time_iso = value
        dt = p1.aware_time(value)
        blocked = self.clock_edit.blockSignals(True)
        self.clock_edit.setDateTime(QDateTime.fromMSecsSinceEpoch(int(dt.timestamp() * 1000)))
        self.clock_edit.blockSignals(blocked)
        self.update_reading_label()

    def _environment_edited(self) -> None:
        if self.measurement_id is None and any(edit.text().strip() for edit in self.environment_fields.values()):
            self.measurement_id = uuid.uuid4().hex
            self._stamp(wall_iso())

    def _correct_reading_time(self, _value) -> None:
        if self.origin is None:
            if self.measurement_id is None:
                self.measurement_id = uuid.uuid4().hex
            self.reading_time_iso = wall_iso(self.clock_edit.dateTime().toMSecsSinceEpoch() / 1000)
            self.update_reading_label()

    def clear_environment(self) -> None:
        self.origin = self.offered_reading = self.measurement_id = self.reading_time_iso = None
        self._last_entry = None
        self.confirm_reading.hide()
        self.find_reading.show()
        for edit in self.environment_fields.values():
            edit.clear()
            edit.setReadOnly(False)
        self.clock_edit.setEnabled(True)
        blocked = self.clock_edit.blockSignals(True)
        self.clock_edit.setDateTime(QDateTime.currentDateTime())
        self.clock_edit.blockSignals(blocked)
        self.update_reading_label()

    def offer_reading(self, row: dict | None) -> None:
        self.offered_reading = row
        self.confirm_reading.setVisible(row is not None)
        self.find_reading.setVisible(row is None)
        self.update_reading_label()
        if row is None:
            self.feedback.setText("未找到同站同批的有效原始实测，请测量。")

    def _accept_reading(self) -> None:
        row = self.offered_reading
        if row is None:
            return
        origin = {"session_id": row["session_id"], "reading_id": row["reading_id"]}
        if origin == self.origin:
            self.offered_reading = None
            self.confirm_reading.hide()
            self.find_reading.show()
            self.update_reading_label()
            return
        self.clear_environment()
        self.measurement_id = uuid.uuid4().hex
        self.origin = origin
        self._stamp(row["reading_time_iso"])
        for key, edit in self.environment_fields.items():
            edit.setText(str(row[key]) if row.get(key) is not None else "")
            edit.setReadOnly(True)
        self.clock_edit.setEnabled(False)

    def update_reading_label(self) -> None:
        if self.offered_reading:
            title = "可引用"
            iso = self.offered_reading["reading_time_iso"]
        elif self.reading_time_iso:
            title = "已选引用" if self.origin else "本次读表"
            iso = self.reading_time_iso
        else:
            self.env_time_label.setText("输入读数时自动记录时间")
            return
        age = (p1.aware_time(wall_iso()) - p1.aware_time(iso)).total_seconds()
        warning = " · 超过60秒，建议重新测量" if age > p1.ENV_WINDOW_S else ""
        display = p1.aware_time(iso).astimezone().strftime("%m-%d %H:%M:%S")
        self.env_time_label.setText(f"{title} {display} · 距今 {max(0, int(age))} 秒{warning}")
        self.env_time_label.setToolTip(iso)

    def _mark_profile_missing(self) -> None:
        for _, _, edit, _ in self._profile_entries:
            if not edit.text().strip():
                edit.setText("缺答")
        if self.sex.currentData() == "unset":
            self.sex.setCurrentIndex(self.sex.findData(None))

    def unfilled_profile(self) -> list[str]:
        pending = [label for _, label, edit, _ in self._profile_entries if not edit.text().strip()]
        if self.sex.currentData() == "unset":
            pending.append("性别")
        return pending

    def profile(self) -> dict:
        sex = self.sex.currentData()
        profile = {"sex": None if sex == "unset" else sex}
        for key, label, edit, parse in self._profile_entries:
            text = edit.text().strip()
            try:
                missing = not text or (self.ordered_profile and text == "缺答")
                profile[key] = None if missing else parse(text)
            except ValueError as exc:
                hint = "或填写「缺答」" if self.ordered_profile else "或留空"
                raise ValueError(f"{label}请输入数字，{hint}") from exc
        return profile

    def payload(self) -> dict:
        environment = None
        fields = {key: edit.text().strip() or None for key, edit in self.environment_fields.items()}
        if self.measurement_id and (any(value is not None for value in fields.values())
                                    or self.measurement_id == self.saved_measurement_id):
            draft = {**fields, "measurement_id": self.measurement_id, "reading_time_iso": self.reading_time_iso,
                     "instrument_note": self.instrument_edit.text(), "operator_note": self.operator_note.text(),
                     "origin": self.origin}
            if self._last_entry is None or self._last_entry[0] != draft:
                self._last_entry = draft, wall_iso()
            environment = {**draft, "entered_time_iso": self._last_entry[1]}
            p1.environment_payload(environment)
        payload = {
            "environment": environment, "profile": self.profile(), "clothing": self.clothing.payload(),
            "profile_source_session_id": self.profile_source_session_id,
            "history": {
                "building_stay_code": next(code for code, button in self.stay_buttons.items() if button.isChecked()),
                "special_note": self.special_note.text(),
            },
        }
        if self.ordered_profile:
            payload["profile_missing"] = [key for key, _, edit, _ in self._profile_entries
                                          if edit.text().strip() == "缺答"]
            if self.sex.currentData() is None:
                payload["profile_missing"].append("sex")
        return payload

    def apply_profile(self, profile: dict, source: str | None = None) -> None:
        self.profile_source_session_id = source
        for key, edit in (("age", self.age), ("height_cm", self.height), ("weight_kg", self.weight)):
            value = profile.get(key)
            edit.setText(str(value) if value is not None else "")
        sex = profile.get("sex", "unset" if self.ordered_profile else None)
        self.sex.setCurrentIndex(max(self.sex.findData(sex), 0))

    def saved(self, payload: dict, message: str) -> None:
        if payload.get("environment"):
            self.saved_measurement_id = payload["environment"]["measurement_id"]
        self.feedback.setText(message)

    def reset_person(self, *, keep_instrument: bool) -> None:
        self.clear_environment()
        self.saved_measurement_id = None
        self.operator_note.clear()
        if not keep_instrument:
            self.instrument_edit.clear()
        self.apply_profile({})
        self.stay_buttons["unknown"].setChecked(True)
        self.special_note.clear()
        self.clothing.reset_selection()
        self._sync_clothing_buttons()
        self.feedback.clear()
        for toggle in self.folds:
            toggle.setChecked(False)
