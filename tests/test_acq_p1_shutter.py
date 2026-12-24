"""快门版 P1 的硬件无关回归。"""

from __future__ import annotations

import csv
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import numpy as np

from acq.app import build_controller, main
from acq.backends.mock import MockBackend
from acq.config import AppConfig
from acq.controller import AcquisitionController
from acq.export import read_tiff_array
from acq.p1_shutter import CSV_FIELDS, VERSION, ShutterVisit
from acq.util import read_json, wall_iso


def details(temp=22):
    return {
        "profile": {"age": 24, "sex": "female", "height_cm": 170, "weight_kg": 65},
        "clothing": {"groups": {"base_layer": ["underwear"], "outer": ["none"], "top": ["long_shirt", "thin_sweater"],
                                "bottom": ["regular_pants"], "socks": ["normal"], "shoes": ["normal"]},
                     "other_note": None},
        "history": {"building_stay_code": "15_to_30", "special_note": ""},
        "environment": {"air_temp_c": temp, "rh_pct": 44, "instrument_note": "模拟温湿度仪",
                        "measurement_id": uuid.uuid4().hex, "reading_time_iso": wall_iso(),
                        "entered_time_iso": wall_iso()},
    }


class ShutterStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = AppConfig(mock=True, preset=VERSION, output_root=str(self.root))
        config.storage.disk_stop_gb = 0
        self.camera = AcquisitionController(config, backend=MockBackend(config.camera, width=80, height=64))
        self.camera.connect()
        self.addCleanup(self.camera.shutdown)
        self.store = ShutterVisit(self.root, config.clothing_catalog, True)

    def begin(self, subject="P001"):
        return self.store.begin(subject, "食堂", "2", "模拟", True, "project_only",
                                details(), self.camera.p1_shutter_config().to_dict())

    def trigger(self, pose, count):
        return self.store.capture(pose, count, (time.monotonic(), wall_iso()), self.camera)

    def rows(self):
        with (self.root / "samples.csv").open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            self.assertEqual(reader.fieldnames, list(CSV_FIELDS))
            return list(reader)

    def test_single_repeat_partial_correct_refill_and_retry(self):
        self.begin()
        directory = self.store.directory
        time.sleep(.15)
        self.assertEqual([path.name for path in directory.iterdir()], ["visit.json"])
        first = self.trigger("front", 1)
        self.assertEqual(len(first["images"]), 1)
        self.assertEqual(len(self.trigger("front", 1)["images"]), 1)
        self.assertTrue(self.store.doc["bursts"][1]["repeat_pose"])
        first_mark = (time.monotonic(), wall_iso())
        self.store.submit({"TSV": -1, "TCV": 1, "TPV": 1}, first_mark)
        time.sleep(.1)
        self.assertEqual(len(list(directory.glob("*.tiff"))), 2)
        source = self.camera.p1_shutter_frame
        calls = 0

        def partial(*args):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise RuntimeError("模拟第三张发生超时")
            return source(*args)

        with patch.object(self.camera, "p1_shutter_frame", side_effect=partial):
            burst = self.trigger("left", 3)
        self.assertEqual(len(burst["images"]), 2)
        self.assertEqual(burst["not_saved"], 1)
        self.assertIn("超时", burst["failures"][0]["reason"])
        correction = (time.monotonic(), wall_iso())
        self.store.submit({"TSV": 0, "TCV": 0, "TPV": 0}, correction, correction=True)
        with self.assertRaises(ValueError):
            self.store.submit({"TSV": 0, "TCV": 0, "TPV": 0}, correction)
        with patch("acq.p1_shutter.write_csv_atomic", side_effect=PermissionError("模拟 Excel 占用")):
            with self.assertRaises(PermissionError):
                self.store.complete(details(23))
        self.assertEqual(self.store.doc["status"], "finalizing")
        self.store.complete(details(23))
        self.store.complete(details(23))
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["image_id"] for row in rows}), 4)
        self.assertTrue(all(row["tsv"] == "0" and row["air_temp_c"] == "23.0" and row["clo"] == "0.73" for row in rows))
        self.assertTrue(all(row["vote_time_iso"] == first_mark[1] for row in rows))
        self.assertTrue(all((float(row["delta_s"]) < 0) == (row["pose"] == "front") for row in rows))
        doc = read_json(str(directory / "visit.json"))
        self.assertNotIn("statement", doc["consent"])
        self.assertNotIn("statement_version", doc["consent"])
        self.assertEqual({row["sharing_scope"] for row in rows}, {"project_only"})
        self.assertEqual(doc["vote_revisions"][-1]["submitted_time_iso"], correction[1])
        self.assertEqual(doc["vote_revisions"][-1]["correction_of_version"], 1)
        self.assertEqual(len(list(directory.glob("*.tiff"))), 4)
        self.assertEqual(len(list(directory.glob("*.png"))), 4)
        self.assertFalse(any(path.is_dir() for path in directory.iterdir()))
        self.assertFalse(list(self.root.rglob("*.mp4")))
        with np.load(directory / "raw_ad.npz") as data:
            self.assertEqual(set(data.files), {row["image_id"] for row in rows})
            for image in doc["images"]:
                cal = doc["calibrations"][image["calibration_id"]]
                calculated = data[image["image_id"]].astype(np.float32) * np.float32(cal["a"]) + np.float32(cal["b"])
                np.testing.assert_array_equal(calculated, read_tiff_array(str(directory / image["tiff_path"])))
        self.store.handoff()
        result = self.begin()
        self.assertEqual(result["visit_id"], "P001_V02")
        self.trigger("front", 1)
        with self.assertRaisesRegex(ValueError, "问卷尚未提交"):
            self.store.complete(details())
        self.assertEqual(self.store.doc["status"], "active")
        self.assertEqual(len(list(self.store.directory.glob("*.tiff"))), 1)
        self.store.complete(details(), aborted=True)
        second = self.rows()[-1]
        self.assertEqual(second["visit_id"], "P001_V02")
        self.assertEqual([second[k] for k in ("vote_id", "vote_time_iso", "tsv", "delta_s")], [""] * 4)

    def test_recovery_does_not_drop_captured_photo(self):
        doc = self.begin()
        doc["consent"].update(statement_version="legacy-v1", statement="Previously recorded text")
        legacy_consent = dict(doc["consent"])
        self.trigger("right", 1)
        resumed = ShutterVisit(self.root, self.camera.config.clothing_catalog, True)
        self.assertEqual(resumed.recover_interrupted(), 1)
        self.assertEqual(resumed.recover_interrupted(), 0)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sharing_scope"], "project_only")
        restored = read_json(str(self.root / "P001_V01" / "visit.json"))
        self.assertEqual(restored["status"], "interrupted")
        self.assertEqual(restored["consent"], legacy_consent)


class ShutterWindowTest(unittest.TestCase):
    def test_no_argument_launch_uses_camera_defaults_without_consent_file(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication

        from acq.backends.real import RealBackend
        from acq.ui.p1_shutter_window import ShutterWindow

        app = QApplication.instance() or QApplication([])
        observed = []

        def inspect_window():
            window = next(w for w in app.topLevelWidgets() if isinstance(w, ShutterWindow) and w.isVisible())
            observed.append((window.config, window.approved.isEnabled(), window.begin.isEnabled()))
            window.close()
            until = time.monotonic() + 3
            while window.isVisible() and time.monotonic() < until:
                QTest.qWait(20)
            return int(window.isVisible())

        previous_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as root:
            try:
                os.chdir(root)
                with (
                    patch.dict(os.environ, {"ACQ_CAMERA_PASSWORD": ""}),
                    patch("acq.app.logs.setup_logging"),
                    patch("acq.app.logs.install_exception_hooks"),
                    patch.object(RealBackend, "connect") as connect,
                    patch.object(QApplication, "exec", side_effect=inspect_window),
                ):
                    self.assertEqual(main([]), 0)
                    Path("approved_consent.json").write_text("{", encoding="utf-8")
                    self.assertEqual(main([]), 0)
                    connect.assert_not_called()
                self.assertFalse(Path("WinterP1").exists())
            finally:
                os.chdir(previous_directory)

        config, approved, begin = observed[0]
        self.assertFalse(config.mock)
        self.assertEqual(config.output_root, "WinterP1")
        self.assertEqual((config.camera.host, config.camera.user, config.camera.password),
                         ("192.168.1.123", "admin", "admin"))
        self.assertEqual((approved, begin), (True, False))
        self.assertEqual(observed[1][1:], (True, False))

    def test_hotkey_focus_repeat_and_handoff(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QEvent, QSettings, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication

        from acq.ui.p1_shutter_window import ShutterWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as root:
            config = AppConfig(mock=True, preset=VERSION, output_root=root, operator="mock")
            settings_path = str(Path(root) / "setup-test.ini")
            settings = QSettings(settings_path, QSettings.Format.IniFormat)
            test_window = ShutterWindow(config, build_controller(config), settings=settings)
            test_window.show()
            test_window.activateWindow()

            def wait(predicate):
                until = time.monotonic() + 8
                while not predicate() and time.monotonic() < until:
                    QTest.qWait(20)
                self.assertTrue(predicate(), test_window.status.text())

            try:
                self.assertFalse(test_window.auto_focus.isEnabled())
                test_window.connect_camera.click()
                wait(lambda: test_window.controller.connected and test_window._task is None)
                self.assertTrue(test_window.auto_focus.isEnabled())
                test_window.auto_focus.click()
                self.assertFalse(test_window.auto_focus.isEnabled())
                wait(lambda: test_window._task is None and "自动对焦完成" in test_window.status.text())
                self.assertEqual(test_window.controller.read_camera_config().focus.auto_focus_calls, 1)
                self.assertFalse(test_window.begin.isEnabled())
                test_window.subject.setText("P001")
                test_window.details.location.setEditText("食堂")
                test_window.details.distance.setText("2.35")
                test_window.details.instrument_edit.setText("模拟仪表")
                test_window.details.age.setText("24")
                test_window.details.quick["top", ("long_shirt",)].click()
                test_window.details.quick["shoes", ("normal",)].click()
                test_window.details.quick["socks", ("thick",)].click()
                self.assertFalse(test_window.details.folds[2].isChecked())
                self.assertEqual(test_window.details.clothing.selection()["socks"], ["thick"])
                test_window.approved.setChecked(True)
                test_window.scope_buttons["request"].setChecked(True)
                self.assertTrue(test_window.begin.isEnabled())
                test_window.begin.click()
                wait(lambda: test_window.store.doc is not None and test_window._task is None)
                self.assertIn("TSV、TCV、TPV", test_window.notice.text())
                test_window.shutter_mode.setCurrentIndex(0)
                test_window.answers["TSV"].setFocus()
                QTest.keyClick(test_window.answers["TSV"], Qt.Key.Key_1)
                test_window.preview.setFocus()
                repeat = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_2, Qt.KeyboardModifier.NoModifier, "2", True, 1)
                QApplication.sendEvent(test_window.preview, repeat)
                QTest.qWait(100)
                self.assertEqual(list(Path(root).rglob("*.tiff")), [])
                QTest.keyClick(test_window.preview, Qt.Key.Key_3)
                wait(lambda: "右转 1/1" in test_window.status.text() and test_window._task is None)
                missing = "、".join(key for key, field in test_window.answers.items()
                                   if field.currentData() == "unset")
                self.assertIn(f"问卷未填写：{missing}", test_window.notice.text())
                self.assertIn("空气温度", test_window.notice.text())
                test_window.finish.click()
                self.assertIn("本位尚未完成", test_window.status.text())
                self.assertEqual(test_window.store.doc["status"], "active")
                self.assertEqual(len(list(Path(root).rglob("*.tiff"))), 1)
                for answer in test_window.answers.values():
                    answer.setCurrentIndex(answer.findData(0))
                self.assertIn("已填写但未提交", test_window.notice.text())
                test_window.finish.click()
                self.assertEqual(test_window.store.doc["status"], "active")
                test_window.submit_vote.click()
                wait(lambda: test_window._task is None and test_window.store.doc["vote_revisions"])
                test_window.correct.click()
                tcv = test_window.answers["TCV"]
                tcv.setCurrentIndex(tcv.findData(None))
                test_window.finish.click()
                self.assertIn("更正未保存", test_window.notice.text())
                self.assertEqual(test_window.store.doc["status"], "active")
                test_window.submit_vote.click()
                wait(lambda: test_window._task is None and len(test_window.store.doc["vote_revisions"]) == 2)
                self.assertIn("缺答：TCV", test_window.notice.text())
                test_window.details.age.setText("oops")
                test_window.finish.click()
                self.assertIn("年龄请输入数字", test_window.error_notice.text())
                test_window.details.age.setText("24")
                test_window.finish.click()
                wait(lambda: test_window.store.doc is None and test_window._task is None)
                self.assertFalse(test_window.notice.isVisible())
                self.assertFalse(test_window.error_notice.isVisible())
                with (Path(root) / "samples.csv").open(encoding="utf-8-sig", newline="") as stream:
                    row = next(csv.DictReader(stream))
                    self.assertEqual(row["sharing_scope"], "request")
                    self.assertEqual((row["tsv"], row["tcv"], row["tpv"]), ("0", "", "0"))
                clothing = read_json(str(Path(root) / "P001_V01" / "visit.json"))["clothing"]["groups"]
                self.assertEqual(clothing["shoes"]["codes"], ["normal"])
                self.assertEqual(clothing["socks"]["codes"], ["thick"])
                self.assertFalse(test_window.approved.isChecked())
                self.assertTrue(test_window.scope_buttons["undecided"].isChecked())
                self.assertEqual(test_window.subject.text(), "")
                self.assertEqual(test_window.details.age.text(), "")
                self.assertFalse(any(button.isChecked() for button in test_window.details.quick.values()))
                self.assertTrue(all(field.currentData() == "unset" for field in test_window.answers.values()))
                self.assertEqual(test_window.details.location.currentText(), "食堂")
                self.assertEqual(test_window.details.distance.text(), "2.35")
                self.assertEqual(test_window.details.instrument_edit.text(), "模拟仪表")
                self.assertTrue(test_window.controller.connected)
            finally:
                test_window.close()
                wait(lambda: not test_window.isVisible())

            settings.sync()
            restored = ShutterWindow(config, build_controller(config),
                                     settings=QSettings(settings_path, QSettings.Format.IniFormat))
            restored.show()
            try:
                self.assertEqual(restored.details.location.currentText(), "食堂")
                self.assertEqual(restored.details.distance.text(), "2.35")
                self.assertFalse(any(button.isChecked() for button in restored.details.quick.values()))
            finally:
                restored.close()
                wait(lambda: not restored.isVisible())
