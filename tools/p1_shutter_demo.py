"""通过正常 acq GUI 和 Qt 测试输入完成一场模拟快门验收。"""

from __future__ import annotations

import argparse
import csv
import json
import traceback
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QRadioButton

from acq.app import main as acq_main
from acq.export import read_tiff_array
from acq.ui.p1_shutter_window import ShutterWindow
from acq.util import sha256_file


def verify_output(root: Path, evidence: Path) -> None:
    directory = root / "P001_V01"
    table = root / "samples.csv"
    assert {item.name for item in root.iterdir()} == {directory.name, table.name}
    blob = table.read_bytes()
    assert blob.startswith(b"\xef\xbb\xbf")
    with table.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    doc = json.loads((directory / "visit.json").read_text(encoding="utf-8"))
    assert len(rows) == len({row["image_id"] for row in rows}) == len(doc["images"]) == 9
    assert len(list(directory.glob("*.tiff"))) == len(list(directory.glob("*.png"))) == 9
    assert all(path.is_file() for path in directory.iterdir())
    near = 0
    with np.load(directory / "raw_ad.npz", allow_pickle=False) as raw:
        assert set(raw.files) == {row["image_id"] for row in rows}
        for row, image in zip(rows, doc["images"], strict=True):
            assert row["image_id"] == image["image_id"]
            delta = float(row["delta_s"])
            assert delta >= 0
            tiff, png = root / row["tiff_path"], root / row["png_path"]
            for name, path in (("tiff", tiff), ("png", png)):
                assert image["sha256"][name] == sha256_file(str(path))
            cal = doc["calibrations"][image["calibration_id"]]
            ad, temp = raw[row["image_id"]], read_tiff_array(str(tiff))
            assert temp.shape == ad.shape == (512, 640) and temp.dtype == np.float32 and ad.dtype == np.uint16
            np.testing.assert_array_equal(temp, ad.astype(np.float32) * np.float32(cal["a"]) + np.float32(cal["b"]))
            preview = QImage(str(png))
            assert preview.format() == QImage.Format.Format_Grayscale8
            pixels = np.frombuffer(preview.constBits(), dtype=np.uint8)
            pixels = pixels.reshape(preview.height(), preview.bytesPerLine())[:, :preview.width()]
            np.testing.assert_array_equal(pixels, np.rint(np.clip((temp - 20) / 20, 0, 1) * 255).astype(np.uint8))
            near += image["live_video_pair_check"]["status"] == "near_receive_time"
    tree = [f"{root.name}/", "├── samples.csv", "└── P001_V01/"]
    filenames = sorted(directory.iterdir())
    tree.extend("    " + ("└── " if i == len(filenames) - 1 else "├── ") + path.name
                for i, path in enumerate(filenames))
    (evidence / "directory-tree.txt").write_text("\n".join(tree) + "\n", encoding="utf-8")
    lines = blob.decode("utf-8-sig").splitlines()
    audit = {
        "image_ids": 9, "csv_rows": 9, "tiff_files": 9, "png_files": 9, "ad_arrays": 9,
        "all_calibration_and_grayscale_pixels_equal": True, "near_live_video_matches": near,
        "deltas_s_by_pose": {pose: [float(row["delta_s"]) for row in rows if row["pose"] == pose]
                             for pose in ("front", "left", "right")},
        "csv_header_and_examples": [lines[0], lines[1], lines[4], lines[7]],
    }
    (evidence / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(output: Path, screenshots: Path, font: Path | None) -> int:
    if output.exists() and any(output.iterdir()):
        raise ValueError("模拟验收需要空输出目录")
    screenshots.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    if font:
        family = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(font)))
        if not family:
            raise ValueError("无法加载截图字体")
        app.setFont(QFont(family[0], 9))
    failed = False

    def exercise() -> None:
        nonlocal failed
        window = next(widget for widget in app.topLevelWidgets() if isinstance(widget, ShutterWindow))
        window.resize(1366, 768)
        window.activateWindow()

        def wait(predicate):
            for _ in range(300):
                if predicate():
                    return
                QTest.qWait(30)
            raise AssertionError(window.status.text())

        def click(widget):
            assert widget.isEnabled() and widget.isVisible(), widget
            if isinstance(widget, (QCheckBox, QRadioButton)):
                QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPoint(9, widget.height() // 2))
            else:
                QTest.mouseClick(widget, Qt.MouseButton.LeftButton)

        def shot(name):
            QTest.qWait(150)
            assert window.grab().save(str(screenshots / f"{name}.png"))

        try:
            click(window.connect_camera)
            wait(lambda: window.controller.connected and window._task is None)
            click(window.auto_focus)
            wait(lambda: window._task is None and "自动对焦完成" in window.status.text())
            click(window.generate)
            wait(lambda: window.subject.text() == "P001")
            click(window.approved)
            click(window.scope_buttons["project_only"])
            shot("01-registration-and-shutters")
            window.tabs.setCurrentIndex(1)
            details = window.details
            details.location.setEditText("第一食堂一楼")
            details.age.setText("24")
            details.sex.setCurrentIndex(details.sex.findData("female"))
            details.height.setText("170")
            details.weight.setText("65")
            details.stay_buttons["15_to_30"].click()
            details.instrument_edit.setText("模拟温湿度仪")
            for key, value in zip(details.environment_fields, ("22.8", "44.2", "22.4", "0.15")):
                details.environment_fields[key].setText(value)
            for group, codes in (
                ("base_layer", {"underwear", "no_thermal_layer"}), ("top", {"long_shirt", "thin_sweater"}),
                ("outer", {"none"}), ("bottom", {"regular_pants"}),
            ):
                # 同一详细衣物控件的按键事件，快捷区域也会立即反映其选择。
                details.folds[2].setChecked(True)
                for code in codes:
                    details.clothing._buttons[group][code].click()
            details.folds[2].setChecked(False)
            click(details.quick["shoes", ("normal",)])
            click(details.quick["socks", ("normal",)])
            assert "0.73" in window.clo.text(), window.clo.text()
            shot("02-clothing-and-clo")
            window.tabs.setCurrentIndex(0)
            click(window.begin)
            wait(lambda: window._task is None and window.store.doc is not None)
            visit_dir = output / "P001_V01"
            QTest.qWait(650)
            assert not list(visit_dir.glob("*.tiff"))
            assert all(not shutter.isEnabled() for shutter in window.shutters.values())
            assert not window.finish.isEnabled()
            assert window.store.doc["status"] == "active"
            assert "TSV、TCV、TPV" in window.notice.text()
            shot("03a-questionnaire-missing")
            for key, code in (("TSV", -1), ("TCV", 1), ("TPV", 1)):
                answer = window.answers[key]
                answer.setFocus()
                QTest.keyClick(answer, Qt.Key.Key_2)
                answer.setCurrentIndex(answer.findData(code))
            assert not list(visit_dir.glob("*.tiff"))
            assert "已填写但未提交" in window.notice.text()
            shot("03b-questionnaire-not-submitted")
            click(window.submit_vote)
            wait(lambda: window._task is None and "已保存第 1 版" in window.vote_display.text())
            QTest.qWait(500)
            assert not list(visit_dir.glob("*.tiff"))
            assert not window.finish.isEnabled()
            assert "待拍 正面、左转、右转" in window.notice.text()
            shot("03-vote-submitted")
            click(window.shutters["front"])
            wait(lambda: window._task is None and "正面 3/3 张已保存" in window.status.text())
            assert not window.finish.isEnabled()
            QTest.keyClick(window.preview, Qt.Key.Key_2)
            wait(lambda: window._task is None and "左转 3/3 张已保存" in window.status.text())
            assert not window.finish.isEnabled()
            click(window.shutters["right"])
            wait(lambda: window._task is None and "右转 3/3 张已保存" in window.status.text())
            assert window.finish.isEnabled()
            shot("04-nine-captures")
            click(window.finish)
            wait(lambda: window._task is None and window.store.doc is None)
            with (output / "samples.csv").open(encoding="utf-8-sig", newline="") as csv_file:
                assert {row["sharing_scope"] for row in csv.DictReader(csv_file)} == {"project_only"}
            assert all(not radio.isChecked() for code, radio in window.scope_buttons.items() if code != "undecided")
            assert not window.subject.text() and not window.approved.isChecked()
            assert window.details.location.currentText() == "第一食堂一楼"
            shot("05-completed")
        except Exception:
            failed = True
            traceback.print_exc()
        finally:
            window.close()

    QTimer.singleShot(0, exercise)
    result = acq_main(["--mock", "--preset", "winter_p1_v2", "--operator", "模拟操作员",
                       "--output", str(output), "--log", str(screenshots / "demo.log")])
    if not failed and result == 0:
        verify_output(output, screenshots.parent)
    return 1 if failed else result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument("--font", type=Path)
    args = parser.parse_args()
    return run(args.output.resolve(), args.screenshots.resolve(), args.font)


if __name__ == "__main__":
    raise SystemExit(main())
