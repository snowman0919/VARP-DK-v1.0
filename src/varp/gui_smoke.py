"""Real offscreen Qt smoke for the G09 desktop workbench."""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from PySide6 import QtCore, QtGui, QtTest, QtWidgets

from varp.gui import MainWindow, SmokeGate, TABS, create_application
from varp.gui_model import ROOT
from varp.workbench_support import sha256_file


RUN_A = "g09-structure-a"
RUN_D = "g09-structure-d"
RUN_STOP = "g09-stop-active"
EXPORT = Path("results/workbench/exports/g09-structure-d")


def _wait(window: MainWindow, predicate: Any, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        window.windowHandle()
        QtCore.QCoreApplication.processEvents(
            QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50
        )
        if time.monotonic() >= deadline:
            raise RuntimeError("G09 GUI smoke timeout")
        time.sleep(0.005)


def _configure_rendering() -> None:
    required = {
        "QT_QPA_PLATFORM": "offscreen",
        "QT_STYLE_OVERRIDE": "Fusion",
        "QT_SCALE_FACTOR": "1",
        "QT_FONT_DPI": "96",
        "LC_ALL": "C",
    }
    for name, value in required.items():
        if os.environ.get(name) != value:
            raise RuntimeError(f"G09 render environment mismatch: {name}")
    if locale.setlocale(locale.LC_ALL, None) != "C":
        raise RuntimeError("G09 locale mismatch")
    QtCore.QLocale.setDefault(QtCore.QLocale.c())


def _save_png(window: MainWindow, destination: Path) -> dict[str, Any]:
    window.tabs.setCurrentIndex(TABS.index("Results"))
    focused = window.focusWidget()
    if focused is not None:
        focused.clearFocus()
    window.resize(1600, 1000)
    window.show()
    for _ in range(5):
        QtCore.QCoreApplication.processEvents()
    image = window.grab().toImage().convertToFormat(
        QtGui.QImage.Format.Format_ARGB32
    )
    if image.width() != 1600 or image.height() != 1000:
        raise RuntimeError("G09 screenshot dimensions mismatch")
    writer = QtGui.QImageWriter(str(destination), b"png")
    writer.setQuality(100)
    writer.setCompression(9)
    if not writer.write(image):
        raise RuntimeError(f"G09 screenshot failed: {writer.errorString()}")
    return {
        "path": destination.relative_to(ROOT).as_posix(),
        "width": image.width(),
        "height": image.height(),
        "sha256": sha256_file(destination),
    }


def _run_impl(
    output: Path = Path("build/g09-smoke"),
    *,
    root: Path = ROOT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    result_root = root / "results/workbench"
    if result_root.exists() and any(result_root.iterdir()):
        raise RuntimeError("GUI_SMOKE_RESULT_ROOT_NOT_EMPTY")
    output_path = output if output.is_absolute() else root / output
    output_path.mkdir(parents=True, exist_ok=True)
    _configure_rendering()
    app = create_application([])
    if QtGui.QGuiApplication.platformName() != "offscreen":
        raise RuntimeError("G09 QPA platform mismatch")
    window = MainWindow(root)
    window.resize(1600, 1000)
    window.show()
    window.setStyleSheet(
        "* { color: #111827; background-color: #f8fafc; } "
        "QPushButton { background-color: #dbeafe; padding: 6px; } "
        "QTabBar::tab:selected { background-color: #bfdbfe; }"
    )
    _wait(
        window,
        lambda: window.worker_thread is None and window.config is not None,
    )
    events: list[dict[str, Any]] = []
    observed_tabs = [
        window.tabs.tabText(index) for index in range(window.tabs.count())
    ]
    if observed_tabs != list(TABS):
        raise RuntimeError("G09 observed tab order mismatch")
    for index, title in enumerate(observed_tabs):
        page = window.tabs.widget(index)
        if (
            page.objectName() != f"tab{title}"
            or not page.accessibleName()
            or not window.tabs.tabToolTip(index)
        ):
            raise RuntimeError("G09 tab accessibility mismatch")
    interactive_types = (
        QtWidgets.QLineEdit,
        QtWidgets.QSpinBox,
        QtWidgets.QComboBox,
        QtWidgets.QPushButton,
        QtWidgets.QCheckBox,
        QtWidgets.QTableWidget,
        QtWidgets.QTabWidget,
        QtWidgets.QScrollArea,
    )
    for widget in window.findChildren(QtWidgets.QWidget):
        if (
            isinstance(widget, interactive_types)
            and not widget.objectName().startswith("qt_")
            and (
            not widget.objectName()
            or not widget.accessibleName()
            or not widget.toolTip()
            )
        ):
            raise RuntimeError(
                f"G09 widget accessibility mismatch: {widget.objectName()}"
            )
    QtTest.QTest.mouseClick(
        window.environment_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    if window.run_status.text() != "Environment ready":
        raise RuntimeError("G09 GUI doctor action mismatch")

    QtTest.QTest.mouseClick(
        window.new_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(
        window,
        lambda: window.worker_thread is None and window.config is not None,
    )
    preset_a = {
        "structure": window.config["architecture"]["structure"],
        "channels": window.config["memory"]["channels"],
        "links": window.config["links"]["count"],
    }
    if preset_a != {"structure": "A", "channels": 1, "links": 0}:
        raise RuntimeError("G09 Structure A preset mismatch")

    window.run_id.setText(RUN_A)
    event_start = len(window.service_events)
    QtTest.QTest.mouseClick(
        window.run_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    if window.unexpected_error or window.last_run_result is None:
        raise RuntimeError("G09 Structure A run failed")
    run_a = window.last_run_result
    events.extend(window.service_events[event_start:])
    _wait(
        window,
        lambda: window.worker_thread is None
        and window.run_status.text() == f"Loaded {RUN_A}",
    )

    window.preset.setCurrentIndex(1)
    _wait(
        window,
        lambda: window.worker_thread is None
        and window.config is not None
        and window.config["architecture"]["structure"] == "D",
    )
    preset_d = {
        "structure": window.config["architecture"]["structure"],
        "channels": window.config["memory"]["channels"],
        "links": window.config["links"]["count"],
    }
    if preset_d != {"structure": "D", "channels": 4, "links": 2}:
        raise RuntimeError("G09 Structure D preset mismatch")
    window.run_id.setText(RUN_D)
    event_start = len(window.service_events)
    QtTest.QTest.mouseClick(
        window.run_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    if window.unexpected_error or window.last_run_result is None:
        raise RuntimeError("G09 Structure D run failed")
    run_d = window.last_run_result
    events.extend(window.service_events[event_start:])
    _wait(
        window,
        lambda: window.worker_thread is None
        and window.run_status.text() == f"Loaded {RUN_D}",
    )

    gate = SmokeGate()
    event_start = len(window.service_events)
    window.start_run(window.config, RUN_STOP, gate=gate)
    _wait(window, gate.started.is_set)
    QtCore.QCoreApplication.processEvents()
    if window.active_token is None or window.active_token.canceled:
        raise RuntimeError("G09 stop token started canceled")
    QtTest.QTest.mouseClick(
        window.stop_button, QtCore.Qt.MouseButton.LeftButton
    )
    token_canceled = window.active_token.canceled
    _wait(window, window.run_finished.is_set)
    if (
        not token_canceled
        or window.last_error is None
        or window.last_error["error_code"] != "RUN_CANCELED"
    ):
        raise RuntimeError("G09 active Stop wiring mismatch")
    stop_error = window.last_error
    events.extend(window.service_events[event_start:])

    window.result_run.setText(RUN_D)
    QtTest.QTest.mouseClick(
        window.result_load, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    metrics = window.metric_plot.rows
    window.compare_runs.setText(f"{RUN_D},{RUN_A}")
    QtTest.QTest.mouseClick(
        window.compare_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    comparison = window.last_result
    if comparison is None:
        raise RuntimeError("G09 GUI comparison failed")
    if comparison["run_ids"] != [RUN_A, RUN_D]:
        raise RuntimeError("G09 comparison baseline mismatch")
    QtTest.QTest.mouseClick(
        window.waveform_dry_button, QtCore.Qt.MouseButton.LeftButton
    )
    waveform = json.loads(window.waveform_status.text())
    window.evidence_run.setText(RUN_D)
    window.evidence_output.setText(EXPORT.as_posix())
    QtTest.QTest.mouseClick(
        window.evidence_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    if window.last_result is None:
        raise RuntimeError("G09 GUI evidence export failed")
    evidence = window.last_result
    QtTest.QTest.mouseClick(
        window.evidence_button, QtCore.Qt.MouseButton.LeftButton
    )
    _wait(window, window.run_finished.is_set)
    if (
        window.last_error is None
        or window.last_error["error_code"]
        != "EVIDENCE_DESTINATION_EXISTS"
    ):
        raise RuntimeError("G09 repeated GUI export error mismatch")
    repeated_error = window.last_error

    screenshot = _save_png(window, output_path / "screenshot.png")
    events = [
        row
        for row in window.service_events
        if row["run_id"] in {RUN_A, RUN_D, RUN_STOP}
        and row["event"]["command"] == "run"
    ]
    result = {
        "schema_version": "varp.g09.gui-smoke.v1",
        "status": "pass",
        "tabs": observed_tabs,
        "scale_percent": int(window.scale.currentText().rstrip("%")),
        "minimum_size": [
            window.minimumWidth(),
            window.minimumHeight(),
        ],
        "presets": {"a": preset_a, "d": preset_d},
        "runs": {"a": run_a, "d": run_d},
        "stop": {
            "run_id": RUN_STOP,
            "button_clicked": True,
            "token_transition": [False, token_canceled],
            "error": stop_error,
        },
        "metrics": metrics,
        "comparison": comparison,
        "waveform": waveform,
        "evidence": evidence,
        "error": repeated_error,
        "screenshot": screenshot,
    }
    window.close()
    app.processEvents()
    return result, events


def run(
    output: Path = Path("build/g09-smoke"),
    *,
    root: Path = ROOT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    original_run = subprocess.run
    original_popen = subprocess.Popen

    def guarded(command: Any, *args: Any, **kwargs: Any) -> Any:
        words = (
            [str(item) for item in command]
            if isinstance(command, (list, tuple))
            else [str(command)]
        )
        executable = Path(words[0]).name
        if (
            kwargs.get("shell")
            or executable.startswith("python")
            or executable in {"sh", "bash", "dash", "zsh", "fish"}
            or "varp.cli" in words
        ):
            raise RuntimeError("GUI attempted CLI or shell subprocess")
        return original_run(command, *args, **kwargs)

    def guarded_popen(command: Any, *args: Any, **kwargs: Any) -> Any:
        words = (
            [str(item) for item in command]
            if isinstance(command, (list, tuple))
            else [str(command)]
        )
        executable = Path(words[0]).name
        if (
            kwargs.get("shell")
            or executable.startswith("python")
            or executable in {"sh", "bash", "dash", "zsh", "fish"}
            or "varp.cli" in words
        ):
            raise RuntimeError("GUI attempted CLI or shell subprocess")
        return original_popen(command, *args, **kwargs)

    subprocess.run = guarded
    subprocess.Popen = guarded_popen
    try:
        return _run_impl(output, root=root)
    finally:
        subprocess.run = original_run
        subprocess.Popen = original_popen


def main() -> int:
    try:
        result, _ = run()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception as error:
        print(f"G09 GUI SMOKE FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
