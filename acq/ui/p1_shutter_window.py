"""冬季 P1 v2 操作台。相机与落盘任务统一在后台串行执行。"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEvent, QLockFile, QSettings, QThreadPool, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QButtonGroup, QCheckBox, QComboBox, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QRadioButton, QScrollArea, QSplitter, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from .. import p1, p1_clo
from ..clothing import normalize_clothing
from ..p1_shutter import POSES, SHARING, ShutterVisit, missing_poses
from ..scales import SCALE_KEYS, WINTER_P1_SCALES
from ..util import redact, wall_iso
from .tasks import _STYLE, _Task, _TaskReceiver
from .p1_details import P1DetailsPanel
from .panels import CameraPanel
from .preview import PreviewView


def _choice(items) -> QComboBox:
    combo = QComboBox()
    for label, code in items:
        combo.addItem(label, code)
    return combo


class ShutterWindow(QMainWindow):
    def __init__(self, config, controller, *, settings: QSettings | None = None):
        super().__init__()
        self.config, self.controller = config, controller
        self._settings = settings if settings is not None else QSettings("AT600P-Acq", "WinterP1")
        self._setup_key = "mock/last_setup" if config.mock else "camera/last_setup"
        self.store = ShutterVisit(Path(config.output_root).resolve(), config.clothing_catalog, config.mock)
        self._root_lock = None
        self._task = None
        self._receiver = None
        self._closing = False
        self._exit_ready = False
        self._editing_vote = False
        self.setWindowTitle("冬季 P1 快采 · 快门版 v2")
        self.setStyleSheet(_STYLE + """
            QPushButton#shutter { background: #174976; color: white; font-weight: bold;
                                  border: 1px solid #143d61; border-radius: 6px; padding: 6px 8px; }
            QPushButton#shutter:hover { background: #205c91; }
            QPushButton#shutter:disabled { background: #dfe7ee; color: #5b7186; border-color: #cbd7e1; }
            QLabel#p1Error, QLabel#p1Notice { font-weight: bold; border-radius: 5px; padding: 5px 8px; }
            QLabel#p1Error { color: #b71c1c; background: #ffebee; border: 1px solid #e53935; }
            QLabel#p1Notice { color: #714b05; background: #fff4cf; border: 1px solid #e3ba59; }
        """)
        self.resize(config.ui.window_width or 1366, config.ui.window_height or 768)
        root = QWidget()
        layout = QVBoxLayout(root)
        self.error_notice = QLabel()
        self.notice = QLabel()
        for label, name in ((self.error_notice, "p1Error"), (self.notice, "p1Notice")):
            label.setObjectName(name)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.hide()
            layout.addWidget(label)
        head = QHBoxLayout()
        head.addWidget(QLabel("模拟相机" if config.mock else "AT600P"))
        head.addWidget(QLabel("数据目录"))
        self.output = QLineEdit(str(self.store.root))
        self.output.setReadOnly(True)
        head.addWidget(self.output, 1)
        head.addWidget(QLabel("操作员"))
        self.operator = QLineEdit(config.operator)
        self.operator.setMaximumWidth(155)
        head.addWidget(self.operator)
        self.connect_camera = QPushButton("连接相机")
        self.connect_camera.setObjectName("primaryAction")
        self.connect_camera.clicked.connect(self._connect)
        head.addWidget(self.connect_camera)
        layout.addLayout(head)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.preview = PreviewView()
        self.preview.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.preview.setMinimumHeight(275)
        left_layout.addWidget(self.preview, 1)
        toolbar = QHBoxLayout()
        self.auto_focus = QPushButton("自动对焦")
        self.auto_focus.setToolTip("对当前预览中的受试者执行一次相机自动对焦")
        self.auto_focus.clicked.connect(lambda: self._focus_camera("auto", {}))
        toolbar.addWidget(self.auto_focus)
        toolbar.addWidget(QLabel("受试者的左手、右手决定方向"))
        toolbar.addStretch()
        self.shutter_mode = _choice([("单张", 1), ("连拍 3 张", 3)])
        self.shutter_mode.setCurrentIndex(1)
        self.shutter_mode.setAccessibleName("快门模式")
        toolbar.addWidget(self.shutter_mode)
        left_layout.addLayout(toolbar)
        shutters = QHBoxLayout()
        self.shutters = {}
        for pose, title in zip(POSES, ("1  正面拍照", "2  受试者向左转\n拍照", "3  受试者向右转\n拍照")):
            button = QPushButton(title)
            button.setObjectName("shutter")
            button.setMinimumHeight(60)
            button.clicked.connect(lambda _, direction=pose: self._shoot(direction))
            self.shutters[pose] = button
            shutters.addWidget(button, 1)
        left_layout.addLayout(shutters)
        self.counts = QLabel()
        self.counts.setStyleSheet("font-weight: 600; color: #174976;")
        left_layout.addWidget(self.counts)
        self.status = QLabel("连接相机后登记本位。热像仅在按快门时保存。")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        left_layout.addWidget(self.status)
        splitter.addWidget(left)

        self.tabs = QTabWidget()
        self.details = P1DetailsPanel(config.clothing_catalog, quick_footwear=True, ordered_profile=True)
        setup = self._settings.value(self._setup_key)
        if isinstance(setup, dict) and setup.get("location") and setup.get("distance_m"):
            self.details.set_location_history([setup], restore_default=True)
        self.details.save.clicked.connect(self._save_details)
        self.details.load_profile.hide()
        self.details.find_reading.clicked.connect(self._find_reading)
        self.details.location.currentTextChanged.connect(lambda _: self.details.clear_environment())
        self.details.distance.textChanged.connect(lambda _: self.details.clear_environment())
        self.clo = QLabel()
        self.clo.setWordWrap(True)
        self.details.layout().insertWidget(self.details.layout().indexOf(self.details.feedback), self.clo)
        self.details.clothing.selection_changed.connect(self._update_clo)
        self.camera = CameraPanel()
        self.camera.read_requested.connect(lambda: self._run(self.controller.read_camera_config, self.camera.set_snapshot))
        self.camera.apply_requested.connect(lambda settings: self._run(
            lambda: self.controller.apply_camera_settings(settings), self.camera.set_snapshot))
        self.camera.recalibrate_requested.connect(lambda: self._run(
            self.controller.recalibrate, self.camera.set_calibration_result))
        self.camera.focus_requested.connect(self._focus_camera)
        self._build_survey()
        self._tab("环境、受试者与衣物", self.details)
        self._tab("相机与标定", self.camera)
        for combo in (*self.answers.values(), self.details.sex):
            combo.currentIndexChanged.connect(self._update_notice)
        for edit in (*self.details.environment_fields.values(), self.details.age,
                     self.details.height, self.details.weight):
            edit.textChanged.connect(self._update_notice)
        self.details.clothing.selection_changed.connect(self._update_notice)
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([735, 590])
        layout.addWidget(splitter, 1)
        self.setCentralWidget(root)
        self._update_clo()
        self._refresh()
        QApplication.instance().installEventFilter(self)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(85)

    def _tab(self, title: str, body: QWidget) -> None:
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        inside = QWidget()
        layout = QVBoxLayout(inside)
        layout.setContentsMargins(5, 5, 5, 4)
        layout.addWidget(body)
        layout.addStretch()
        scroller.setWidget(inside)
        self.tabs.addTab(scroller, title)

    def _build_survey(self) -> None:
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        self.registration = QGroupBox("本位登记与授权")
        form = QFormLayout(self.registration)
        self.subject = QLineEdit()
        self.subject.setPlaceholderText("匿名编号，复采沿用原编号")
        self.generate = QPushButton("生成编号")
        self.generate.clicked.connect(lambda: self._run(self.store.next_subject, self.subject.setText))
        row = QHBoxLayout()
        row.addWidget(self.subject, 1)
        row.addWidget(self.generate)
        form.addRow("受试者", row)
        self.approved = QCheckBox("已确认受试者签署纸质知情同意书")
        form.addRow(self.approved)
        self.scopes = QButtonGroup(self)
        self.scope_buttons = {}
        for code, text in SHARING.items():
            radio = QRadioButton(text)
            self.scopes.addButton(radio)
            self.scope_buttons[code] = radio
            form.addRow(radio)
        self.scope_buttons["undecided"].setChecked(True)
        self.begin = QPushButton("登记并开始本位")
        self.begin.setObjectName("primaryAction")
        self.begin.clicked.connect(self._begin)
        form.addRow(self.begin)
        self.approved.toggled.connect(self._refresh)
        layout.addWidget(self.registration)
        self.survey = QGroupBox("本轮问卷")
        survey = QFormLayout(self.survey)
        self.answers = {}
        for key in SCALE_KEYS:
            scale = WINTER_P1_SCALES[key]
            combo = _choice([("选择答案", "unset"), ("缺答", None)] +
                            [(f"{item['code']}  {item['label']}", item["code"]) for item in scale["options"]])
            combo.setAccessibleName(key)
            label = QLabel(f"{key} · {scale['question']}")
            label.setWordWrap(True)
            survey.addRow(label, combo)
            self.answers[key] = combo
        self.submit_vote = QPushButton("提交本轮")
        self.submit_vote.clicked.connect(self._submit)
        self.correct = QPushButton("更正本轮")
        self.correct.clicked.connect(self._correction)
        self.vote_display = QLabel()
        self.vote_display.setWordWrap(True)
        survey.addRow(self.submit_vote)
        survey.addRow(self.correct)
        survey.addRow(self.vote_display)
        layout.addWidget(self.survey)
        actions = QHBoxLayout()
        self.finish = QPushButton("完成并下一位")
        self.finish.setObjectName("primaryAction")
        self.finish.clicked.connect(lambda: self._finish(False))
        self.abort = QPushButton("中止并保留已拍照片")
        self.abort.clicked.connect(lambda: self._finish(True))
        self.retake = QPushButton("作废本轮并重采")
        self.retake.clicked.connect(self._void_and_restart)
        for button in (self.finish, self.abort, self.retake):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.last_visit = QLabel()
        self.last_visit.setWordWrap(True)
        self.last_visit.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.last_visit)
        self._tab("登记、共享与问卷", body)

    def eventFilter(self, watched, event) -> bool:
        if (event.type() == QEvent.Type.KeyPress and self.isActiveWindow() and not QApplication.activePopupWidget()
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)):
            poses = {Qt.Key.Key_1: "front", Qt.Key.Key_2: "left", Qt.Key.Key_3: "right"}
            pose = poses.get(event.key())
            focus = QApplication.focusWidget()
            while focus is not None and focus is not self:
                if isinstance(focus, (QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
                    return False
                focus = focus.parentWidget()
            if pose and self.store.doc is not None:
                if not event.isAutoRepeat() and self.shutters[pose].isEnabled():
                    self.shutters[pose].click()
                return True
        return super().eventFilter(watched, event)

    def _run(self, fn, done=None, message: str | None = None) -> None:
        if self._task is not None:
            return
        self.error_notice.hide()
        if message:
            self.status.setText(message)
        task = _Task(fn)

        def drop():
            self._task = self._receiver = None

        def finish(result):
            if done:
                done(result)
            self._refresh()

        def failed(reason):
            self._closing = False
            self._show_error(f"操作失败 · {redact(reason, [self.config.camera.password])}")
            self._refresh()

        receiver = _TaskReceiver(self, finish, failed, drop)
        task.signals.done.connect(receiver.handle_done, Qt.ConnectionType.QueuedConnection)
        task.signals.failed.connect(receiver.handle_failed, Qt.ConnectionType.QueuedConnection)
        self._task, self._receiver = task, receiver
        self._refresh()
        QThreadPool.globalInstance().start(task)

    def _connect(self) -> None:
        def work():
            if self.controller.connected:
                self.controller.disconnect()
                return None
            self.controller.connect()
            return self.controller.read_camera_config()

        def done(camera):
            self.camera.set_snapshot(camera)
            self.status.setText("相机已连接 · 登记本位后可拍照" if camera else "相机已断开")

        self._run(work, done, "正在切换相机连接…")

    def _focus_camera(self, action: str, kwargs: dict) -> None:
        def done(focus):
            self.camera.set_focus_state(focus)
            if action == "auto":
                self.status.setText("自动对焦完成 · 请查看预览确认清晰后拍摄")

        message = "正在自动对焦，请保持姿态…" if action == "auto" else None
        self._run(lambda: self.controller.refocus(action, **kwargs), done, message)

    def _tick(self) -> None:
        if self.controller.connected:
            try:
                frame = self.controller.latest_preview()
                stale = frame is None or frame.age_s() > self.config.camera.max_video_age_s
                self.preview.set_frame(frame, stale=stale, message="等待相机的实时预览" if stale else "")
            except Exception:
                self.preview.set_frame(None, stale=True, message="相机预览不可用")
        else:
            self.preview.clear()
        self.details.update_reading_label()

    def _refresh(self) -> None:
        busy = self._task is not None
        doc = self.store.doc
        active = bool(doc)
        capturing = active and doc["status"] == "active" and not busy
        voided = active and doc["status"] == "voided"
        connected = self.controller.connected
        self.connect_camera.setText("断开相机" if connected else "连接相机")
        self.connect_camera.setEnabled(not busy and (not active or voided))
        self.registration.setEnabled(not busy and not active)
        self.operator.setEnabled(not busy and not active)
        self.details.setEnabled(not busy and (not active or capturing))
        self.details.setup.setEnabled(not active)
        self.details.save.setEnabled(capturing)
        self.camera.setEnabled(not busy)
        self.camera.set_connected(connected)
        self.auto_focus.setEnabled(connected and not busy)
        self.shutter_mode.setEnabled(not busy)
        self.survey.setEnabled(capturing)
        submitted = bool(doc and doc["vote_revisions"])
        self.submit_vote.setVisible(not submitted or self._editing_vote)
        self.submit_vote.setText("保存更正" if self._editing_vote else "提交本轮")
        self.correct.setVisible(submitted and not self._editing_vote)
        for field in self.answers.values():
            field.setEnabled(not submitted or self._editing_vote)
        self.abort.setEnabled(capturing)
        self.retake.setEnabled(not busy and (capturing or voided))
        self.retake.setText("重试开始重采" if voided else "作废本轮并重采")
        self.counts.setText(self._count_text(doc))
        self._update_notice()

    def _show_error(self, text: str) -> None:
        self.status.setText(text)
        self.error_notice.setText(text)
        self.error_notice.show()

    def _unset_questions(self) -> list[str]:
        return [key for key, field in self.answers.items() if field.currentData() == "unset"]

    def _pending_questionnaire(self) -> str:
        doc = self.store.doc
        if not doc or doc["status"] != "active":
            return ""
        revisions = doc["vote_revisions"]
        if revisions:
            saved = revisions[-1]["answers"]
            if self._editing_vote and any(field.currentData() != saved[key]["code"]
                                          for key, field in self.answers.items()):
                return "问卷更正未保存，请点「保存更正」"
            return ""
        if missing := self._unset_questions():
            return f"问卷未填写：{'、'.join(missing)}。请选答案或「缺答」，再提交本轮"
        return "问卷已填写但未提交，请点「提交本轮」"

    def _focus_questionnaire(self) -> None:
        self.tabs.setCurrentIndex(0)
        missing = self._unset_questions()
        (self.answers[missing[0]] if missing else self.submit_vote).setFocus()

    @staticmethod
    def _missing_answers(doc: dict) -> list[str]:
        revisions = doc["vote_revisions"]
        if not revisions:
            return []
        return [key for key, answer in revisions[-1]["answers"].items() if answer["code"] is None]

    def _update_notice(self) -> None:
        doc = self.store.doc
        idle = self._task is None
        unfilled = self.details.unfilled_profile()
        connected = self.controller.connected
        active = bool(doc and doc["status"] == "active")
        self.begin.setEnabled(idle and not doc and connected and self.approved.isChecked() and not unfilled)
        pending = self._pending_questionnaire()
        poses = missing_poses(doc) if active else []
        for button in self.shutters.values():
            button.setEnabled(idle and connected and active and not pending)
        self.finish.setEnabled(idle and bool(doc) and (
            doc["status"] == "finalizing" or (active and not pending and not poses and not unfilled)))
        if not active:
            message = ""
            if doc and doc["status"] == "voided":
                message = "本轮已作废。请点击「重试开始重采」为同一受试者开启新一轮。"
            elif not doc and connected:
                message = (f"第 1 步　先到「环境、受试者与衣物」填写{'、'.join(unfilled)}。"
                           "无法提供的项目可用「空项记缺答」。" if unfilled
                           else "第 1 步　核对资料和纸质同意后，点击「登记并开始本位」。")
            self.notice.setText(message)
            self.notice.setVisible(bool(message))
            return
        if pending:
            parts = [f"第 2 步　{pending}"]
        elif poses:
            parts = [f"第 3 步　待拍 {'、'.join(poses)}，每种姿态至少一张成功照片"]
        elif unfilled:
            parts = ["第 4 步　问卷及三种姿态已齐，请先补齐基本资料或标记缺答"]
        else:
            parts = ["第 4 步　问卷及三种姿态已齐，可以「完成并下一位」"]
        if not pending and (missing_answers := self._missing_answers(doc)):
            parts.append(f"问卷缺答：{'、'.join(missing_answers)}")
        if unfilled:
            parts.append(f"基本资料待补：{'、'.join(unfilled)}")
        optional = [p1.ENV_FIELDS[key][0] for key, edit in self.details.environment_fields.items()
                    if not edit.text().strip()]
        groups = self.details.clothing.selection()
        optional += [label for group, label in (("base_layer", "保暖层"), ("top", "上衣"), ("outer", "外套"),
                                                ("bottom", "下装"), ("shoes", "鞋"), ("socks", "袜"))
                     if group in groups and not groups[group]]
        if optional:
            parts.append(f"可补充：{'、'.join(optional)}")
        self.notice.setText("   ·   ".join(parts))
        self.notice.setVisible(bool(parts))

    @staticmethod
    def _count_text(doc: dict | None) -> str:
        images = (doc or {}).get("images", [])
        return "    ·    ".join(f"{label} {sum(image['pose'] == key and image['status'] == 'saved' for image in images)} 张"
                                 for key, label in POSES.items())

    def _details(self):
        try:
            return self.details.payload()
        except ValueError as exc:
            self._show_error(str(exc))
            return None

    def _lock_root(self) -> None:
        if self._root_lock is not None:
            return
        self.store.root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.store.root / ".winter-p1.lock"))
        if not lock.tryLock(0):
            raise OSError("此数据目录已由另一采集进程打开")
        try:
            self.store.recover_interrupted()
            self._root_lock = lock
        except Exception:
            lock.unlock()
            raise

    def _begin(self) -> None:
        details = self._details()
        if details is None:
            return
        args = (self.subject.text(), self.details.location.currentText(), self.details.distance.text(),
                self.operator.text(), self.approved.isChecked(),
                next(code for code, button in self.scope_buttons.items() if button.isChecked()),
                details)

        def work():
            self._lock_root()
            ok, reason = self.controller.ready()
            if not ok:
                raise ValueError(reason)
            return self.store.begin(*args, self.controller.p1_shutter_config().to_dict())

        def done(doc):
            self.status.setText(f"{doc['visit_id']} 已登记 · 请先提交本轮问卷")
            self.vote_display.setText("本轮未提交")
            self.details.remember_location()
            self._settings.setValue(self._setup_key, {
                key: doc["station"][key] for key in ("location", "distance_m")
            })
            self.tabs.setCurrentIndex(0)
            self.preview.setFocus()

        self._run(work, done, "正在登记并保存本位资料…")

    def _shoot(self, pose: str) -> None:
        stamp = (time.monotonic(), wall_iso())
        count = self.shutter_mode.currentData()

        def done(burst):
            result = f"{POSES[pose]} {len(burst['images'])}/{count} 张已保存"
            if burst["failures"]:
                result += f" · {burst['failures'][0]['reason']}"
                self._show_error(result)
            else:
                self.status.setText(result)
            self.preview.setFocus()

        self._run(lambda: self.store.capture(pose, count, stamp, self.controller), done,
                  f"{POSES[pose]} · 正在等待新源帧并写盘…")

    def _submit(self) -> None:
        stamp = (time.monotonic(), wall_iso())
        codes = {key: field.currentData() for key, field in self.answers.items()}
        if missing := self._unset_questions():
            self.status.setText(f"请为{'、'.join(missing)}选择答案或「缺答」")
            self._focus_questionnaire()
            return
        correction = self._editing_vote

        def done(vote):
            self._editing_vote = False
            anchor = self.store.doc["vote_anchor"]
            self.vote_display.setText(f"已保存第 {vote['version']} 版 · "
                                      + (f"参考 {anchor['time_iso']}" if anchor else "TSV 缺答，参考时刻待有效提交"))
            self.status.setText("问卷已保存，可以继续拍摄")
            self.preview.setFocus()

        self._run(lambda: self.store.submit(codes, stamp, correction=correction), done)

    def _correction(self) -> None:
        self._editing_vote = True
        self._refresh()

    def _reset_questionnaire(self) -> None:
        for field in self.answers.values():
            field.setCurrentIndex(0)
        self.vote_display.clear()
        self._editing_vote = False

    def _void_and_restart(self) -> None:
        doc = self.store.doc
        if not doc or self._task is not None:
            return
        if doc["status"] == "active":
            choice = QMessageBox.question(
                self, "作废本轮并重采",
                f"作废 {doc['visit_id']} 并为同一受试者开启新一轮？\n"
                "原轮保留供核对，新一轮需重新提交问卷和拍齐三种姿态。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return

        def done(new_doc):
            self._reset_questionnaire()
            self.last_visit.setText(f"{doc['visit_id']} 已作废 · {new_doc['visit_id']} 重采已开始")
            self.status.setText("请重新提交问卷，然后拍摄三种姿态")
            self.tabs.setCurrentIndex(0)
            self.answers["TSV"].setFocus()

        self._run(lambda: self.store.void_and_restart(self.controller.p1_shutter_config),
                  done, "正在作废本轮并开启重采…")

    def _finish(self, aborted: bool) -> None:
        if not aborted and (pending := self._pending_questionnaire()):
            self.status.setText(f"本位尚未完成 · {pending}")
            self._focus_questionnaire()
            return
        doc = self.store.doc
        details = {} if doc and doc["status"] == "finalizing" else self._details()
        if details is None:
            return

        def done(doc):
            vote = "问卷已提交" if doc["vote_revisions"] else "问卷未提交"
            if missing := self._missing_answers(doc):
                vote += f"（缺答：{'、'.join(missing)}）"
            self.last_visit.setText(
                f"{doc['visit_id']} · {'中止已保存' if doc['status'] == 'aborted' else '完成并已保存'}"
                f"\n{self._count_text(doc)} · {vote}")
            self.store.handoff()
            self.details.reset_person(keep_instrument=True)
            self._update_clo()
            self.subject.clear()
            self.approved.setChecked(False)
            self.scope_buttons["undecided"].setChecked(True)
            self._reset_questionnaire()
            message = ("本次原始记录已保存，可以登记下一位" if doc["status"] == "aborted"
                       else "本次照片与总表已对账，可以登记下一位")
            self.status.setText(message)
            self.tabs.setCurrentIndex(0)
            self.subject.setFocus()
            if self._closing:
                self._shutdown()

        self._run(lambda: self.store.complete(details, aborted=aborted), done, "正在保存资料并更新总表…")

    def _update_clo(self) -> None:
        payload = self.details.clothing.payload()
        snapshot = normalize_clothing(self.store.catalog, payload["groups"], other_note=payload["other_note"])
        estimate = p1_clo.estimate(snapshot)
        if estimate["clo"] is None:
            value = estimate["known_subtotal_clo"]
            self.clo.setText(f"估算 clo · 已知小计 {value:.2f}（资料不全）" if value is not None else "估算 clo · 待填写")
        else:
            self.clo.setText(f"估算 clo  {estimate['clo']:.2f}")
        self.clo.setStyleSheet("font-weight: 600; color: #174976;")

    def _save_details(self) -> None:
        if (details := self._details()) is not None:
            self._run(lambda: self.store.save_details(details),
                      lambda _: self.details.saved(details, "本次资料已保存。"))

    def _find_reading(self) -> None:
        location, distance = self.details.location.currentText(), self.details.distance.text()
        self._run(lambda: self.store.latest_environment(location, distance), self.details.offer_reading)

    def _shutdown(self) -> None:
        def done(_):
            if self._root_lock:
                self._root_lock.unlock()
            self._exit_ready = True
            self.close()

        self._run(self.controller.shutdown, done, "正在关闭相机…")

    def closeEvent(self, event) -> None:
        if self._exit_ready:
            QApplication.instance().removeEventFilter(self)
            event.accept()
            return
        event.ignore()
        if self._task is not None:
            self.status.setText("当前操作正在收尾，请稍后再关闭。")
            return
        self._closing = True
        if self.store.doc is not None and self.store.doc["status"] != "voided":
            self._finish(True)
        else:
            self._shutdown()
