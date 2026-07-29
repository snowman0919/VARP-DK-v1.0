"""PySide6 desktop workbench backed directly by the G08 service API."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
from typing import Any, Callable

from PySide6 import QtCore, QtGui, QtWidgets

from varp.gui_model import (
    ROOT,
    GuiError,
    comparison_view,
    evidence_destination,
    load_metrics,
    preset_candidate,
    reference_config,
    waveform_record,
)
from varp.workbench import CancellationToken, Workbench, WorkbenchError
from varp.workbench_support import sha256_file


TITLE = "VARP Research Workbench — G09"
TABS = (
    "Environment",
    "Workload",
    "Architecture",
    "Policies",
    "Run",
    "Sweep",
    "Results",
    "Waveform",
    "Evidence",
    "Logs",
)
FONT = ROOT / "assets/fonts/DejaVuSans.ttf"
FONT_SHA256 = "ae7b7855e115a5966d8b1b3f80f254ccc117ec86f9965e202ee2940453837280"


class SmokeGate:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()


class SchemaIntegerValidator(QtGui.QValidator):
    def __init__(self, minimum: int, maximum: int | None = None) -> None:
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum

    def validate(
        self, text: str, position: int
    ) -> tuple[QtGui.QValidator.State, str, int]:
        if not text:
            return (QtGui.QValidator.State.Intermediate, text, position)
        if not text.isascii() or not text.isdigit():
            return (QtGui.QValidator.State.Invalid, text, position)
        value = int(text)
        if value < self.minimum:
            return (QtGui.QValidator.State.Intermediate, text, position)
        if self.maximum is not None and value > self.maximum:
            return (QtGui.QValidator.State.Invalid, text, position)
        return (QtGui.QValidator.State.Acceptable, text, position)


class ServiceWorker(QtCore.QObject):
    event = QtCore.Signal(object)
    completed = QtCore.Signal(object)
    failed = QtCore.Signal(object)
    unexpected = QtCore.Signal(object)
    finished = QtCore.Signal()

    def __init__(
        self,
        root: Path,
        operation_id: str,
        action: Callable[[Workbench], dict[str, Any]],
        gate: SmokeGate | None = None,
    ) -> None:
        super().__init__()
        self.root = root
        self.operation_id = operation_id
        self.action = action
        self.gate = gate

    @QtCore.Slot()
    def execute(self) -> None:
        def callback(event: dict[str, Any]) -> None:
            self.event.emit({"run_id": self.operation_id, "event": event})
            if (
                self.gate is not None
                and event["stage"] == "trace"
                and event["status"] == "start"
            ):
                self.gate.started.set()
                if not self.gate.release.wait(5):
                    raise RuntimeError("smoke stop gate timeout")

        try:
            self.completed.emit(self.action(Workbench(self.root, callback)))
        except WorkbenchError as error:
            envelope = error.envelope()
            envelope["exit_code"] = error.exit_code
            self.failed.emit(envelope)
        except Exception as error:
            self.unexpected.emit(
                {
                    "schema_version": "varp.gui.error.v1",
                    "status": "error",
                    "error_code": "GUI_INTERNAL",
                    "message": f"{type(error).__name__}: {error}",
                }
            )
        finally:
            self.finished.emit()


class MetricPlot(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("metricPlot")
        self.setAccessibleName("Recorded metric bar chart")
        self.setMinimumHeight(300)
        self.rows: list[dict[str, Any]] = []

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#ffffff"))
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        painter.setPen(QtGui.QColor("#172554"))
        title_font = QtGui.QFont(self.font())
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.drawText(24, 32, "Recorded descriptive metrics")
        if not self.rows:
            painter.drawText(24, 70, "No validated run selected")
            return
        values = [
            int(row["value"]) if row["value"] else None for row in self.rows
        ]
        maximum = max((value for value in values if value is not None), default=1)
        baseline = self.height() - 70
        available = max(80, self.height() - 130)
        width = max(48, (self.width() - 80) // len(values) - 24)
        painter.setPen(QtGui.QColor("#334155"))
        painter.drawLine(40, baseline, self.width() - 24, baseline)
        painter.setFont(self.font())
        evidence_colors = {"measured": "#0f766e", "reference": "#7c3aed"}
        legend_x = self.width() - 300
        painter.setPen(QtGui.QColor("#111827"))
        painter.drawText(legend_x, 32, "Legend:")
        painter.fillRect(
            legend_x + 62, 19, 14, 14, QtGui.QColor(evidence_colors["measured"])
        )
        painter.drawText(legend_x + 82, 32, "measured")
        painter.fillRect(
            legend_x + 165, 19, 14, 14, QtGui.QColor(evidence_colors["reference"])
        )
        painter.drawText(legend_x + 185, 32, "reference")
        for index, (row, value) in enumerate(zip(self.rows, values, strict=True)):
            x = 60 + index * ((self.width() - 80) // len(values))
            if value is None:
                painter.drawText(x, baseline - 8, "undefined")
                height = 0
            else:
                height = round(available * value / maximum)
                painter.fillRect(
                    x,
                    baseline - height,
                    width,
                    height,
                    QtGui.QColor(
                        evidence_colors.get(row["evidence_type"], "#7c3aed")
                    ),
                )
            painter.setPen(QtGui.QColor("#111827"))
            if value is not None:
                painter.drawText(x, baseline - height - 8, str(value))
            painter.drawText(
                QtCore.QRect(x - 14, baseline + 8, width + 28, 44),
                QtCore.Qt.AlignmentFlag.AlignHCenter
                | QtCore.Qt.AlignmentFlag.TextWordWrap,
                f"{row['metric_name']}\n{row['unit']}",
            )


def _prepare_widget(
    widget: QtWidgets.QWidget, name: str, accessible: str, tooltip: str
) -> QtWidgets.QWidget:
    widget.setObjectName(name)
    widget.setAccessibleName(accessible)
    widget.setToolTip(tooltip)
    return widget


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, root: Path = ROOT) -> None:
        super().__init__()
        self.root = root.resolve()
        self.setWindowTitle(TITLE)
        self.setObjectName("g09MainWindow")
        self.setAccessibleName("VARP G09 research workbench")
        self.setMinimumSize(1280, 800)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setObjectName("workbenchTabs")
        self.tabs.setAccessibleName("Workbench sections")
        self.tabs.setToolTip("Ten G09 research workbench sections")
        self.setCentralWidget(self.tabs)
        self.tab_pages: dict[str, QtWidgets.QWidget] = {}
        for index, title in enumerate(TABS):
            page = QtWidgets.QWidget()
            page.setObjectName(f"tab{title}")
            page.setAccessibleName(f"{title} tab")
            page.setLayout(QtWidgets.QVBoxLayout())
            scroll = QtWidgets.QScrollArea()
            scroll.setObjectName(f"scroll{title}")
            scroll.setAccessibleName(f"{title} scroll area")
            scroll.setToolTip(f"Scrollable {title} controls")
            scroll.setWidgetResizable(True)
            body = QtWidgets.QWidget()
            body.setObjectName(f"content{title}")
            body.setLayout(QtWidgets.QVBoxLayout())
            scroll.setWidget(body)
            page.layout().addWidget(scroll)
            self.tabs.addTab(page, title)
            self.tabs.setTabToolTip(index, f"{title} research workbench view")
            self.tab_pages[title] = body

        self.config: dict[str, Any] | None = None
        self.inspection: dict[str, Any] | None = None
        self.active_token: CancellationToken | None = None
        self.active_gate: SmokeGate | None = None
        self.worker_thread: QtCore.QThread | None = None
        self.worker: ServiceWorker | None = None
        self.operation_completed: Callable[[dict[str, Any]], None] | None = None
        self.configuration_controls: list[QtWidgets.QWidget] = []
        self.busy_controls: list[QtWidgets.QWidget] = []
        self.last_result: dict[str, Any] | None = None
        self.last_run_result: dict[str, Any] | None = None
        self.last_error: dict[str, Any] | None = None
        self.unexpected_error: dict[str, Any] | None = None
        self.events: list[dict[str, Any]] = []
        self.service_events: list[dict[str, Any]] = []
        self.run_finished = threading.Event()
        self.pending_auto_load: str | None = None
        self.syncing_controls = False
        self._build_ui()
        self.new_configuration()

    def _label(self, tab: str, text: str, name: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        _prepare_widget(label, name, text, text)
        label.setWordWrap(True)
        self.tab_pages[tab].layout().addWidget(label)
        return label

    def _build_ui(self) -> None:
        self.environment_summary = self._label(
            "Environment",
            "Environment not checked",
            "environmentSummary",
        )
        self.environment_button = QtWidgets.QPushButton(
            "Refresh environment"
        )
        _prepare_widget(
            self.environment_button,
            "environmentButton",
            "Refresh environment",
            "Run the G08 environment doctor on the service worker",
        )
        self.environment_button.clicked.connect(self.start_doctor)
        self.tab_pages["Environment"].layout().addWidget(
            self.environment_button
        )
        self.scale = QtWidgets.QComboBox()
        _prepare_widget(
            self.scale, "fontScale", "Font scale", "Presentation font scale"
        )
        self.scale.addItems(["100%", "125%", "150%", "175%", "200%"])
        self.scale.setCurrentText("150%")
        self.scale.currentTextChanged.connect(self.apply_font_scale)
        self.tab_pages["Environment"].layout().addWidget(self.scale)

        self.new_button = QtWidgets.QPushButton("New configuration")
        _prepare_widget(
            self.new_button,
            "newConfigurationButton",
            "New configuration",
            "Load the locked reference and apply Structure A",
        )
        self.new_button.clicked.connect(self.new_configuration)
        self.workload = QtWidgets.QComboBox()
        self.workload.addItems(["attention", "lm_head", "mlp"])
        _prepare_widget(
            self.workload,
            "workloadName",
            "Workload",
            "Select a locked G07 workload",
        )
        self.seed = QtWidgets.QLineEdit()
        self.seed.setValidator(SchemaIntegerValidator(0, 9007199254740991))
        _prepare_widget(self.seed, "runSeed", "Seed", "Deterministic run seed")
        self.repetitions = QtWidgets.QLineEdit()
        self.repetitions.setValidator(SchemaIntegerValidator(1))
        _prepare_widget(
            self.repetitions,
            "runRepetitions",
            "Repetitions",
            "Experiment repetitions",
        )
        self.workload_k = QtWidgets.QLineEdit()
        self.workload_k.setValidator(SchemaIntegerValidator(1))
        _prepare_widget(
            self.workload_k,
            "workloadK",
            "Workload K",
            "Locked workload K dimension",
        )
        self.workload_n = QtWidgets.QLineEdit()
        self.workload_n.setValidator(SchemaIntegerValidator(1))
        _prepare_widget(
            self.workload_n,
            "workloadN",
            "Workload N",
            "Locked workload N dimension",
        )
        self.workload_dimensions = self._label(
            "Workload", "", "workloadDimensions"
        )
        workload_layout = self.tab_pages["Workload"].layout()
        workload_layout.insertWidget(0, self.new_button)
        workload_layout.addWidget(self.workload)
        workload_layout.addWidget(self.seed)
        workload_layout.addWidget(self.repetitions)
        workload_layout.addWidget(self.workload_k)
        workload_layout.addWidget(self.workload_n)

        self.preset = QtWidgets.QComboBox()
        _prepare_widget(
            self.preset,
            "architecturePreset",
            "Architecture preset",
            "Choose a valid atomic architecture preset",
        )
        self.preset.addItems(["Structure A / 1 channel", "Structure D / 4 channels"])
        self.preset.currentIndexChanged.connect(self.apply_selected_preset)
        self.tab_pages["Architecture"].layout().addWidget(self.preset)
        self.channels = QtWidgets.QSpinBox()
        self.channels.setRange(1, 4)
        self.channels.setReadOnly(True)
        _prepare_widget(
            self.channels,
            "memoryChannels",
            "Memory channels",
            "Channels selected by the atomic structure preset",
        )
        self.link_count = QtWidgets.QSpinBox()
        self.link_count.setRange(0, 4)
        self.link_count.setReadOnly(True)
        _prepare_widget(
            self.link_count,
            "linkCount",
            "Link count",
            "Links selected by the atomic structure preset",
        )
        self.link_width = QtWidgets.QComboBox()
        self.link_width.addItems(["32", "64", "128", "256"])
        self.link_clock = QtWidgets.QLineEdit()
        self.link_clock.setValidator(SchemaIntegerValidator(1, 1_000_000_000))
        self.link_latency = QtWidgets.QLineEdit()
        self.link_latency.setValidator(SchemaIntegerValidator(0))
        self.link_fifo = QtWidgets.QLineEdit()
        self.link_fifo.setValidator(SchemaIntegerValidator(1))
        self.credit_latency = QtWidgets.QLineEdit()
        self.credit_latency.setValidator(SchemaIntegerValidator(0))
        self.crc_bytes = QtWidgets.QComboBox()
        self.crc_bytes.addItems(["0", "4"])
        self.error_ppm = QtWidgets.QSpinBox()
        self.error_ppm.setRange(0, 1000000)
        for widget, name, accessible in (
            (self.link_width, "linkWidth", "Link width bits"),
            (self.link_clock, "linkClock", "Link clock MHz"),
            (self.link_latency, "linkLatency", "Link latency cycles"),
            (self.link_fifo, "linkFifo", "Link FIFO depth"),
            (self.credit_latency, "creditLatency", "Credit return cycles"),
            (self.crc_bytes, "crcBytes", "CRC bytes"),
            (self.error_ppm, "errorRate", "Error rate parts per million"),
        ):
            _prepare_widget(widget, name, accessible, accessible)
            self.tab_pages["Architecture"].layout().addWidget(widget)
        self.tab_pages["Architecture"].layout().addWidget(self.channels)
        self.tab_pages["Architecture"].layout().addWidget(self.link_count)
        self.preview = self._label(
            "Architecture", "", "resolvedConfigPreview"
        )
        self.queue_policy = QtWidgets.QComboBox()
        self.queue_policy.addItems(["fifo", "age_aware_fifo", "priority"])
        self.mapping_policy = QtWidgets.QComboBox()
        self.mapping_policy.addItems(
            ["burst_interleaved", "linear", "xor_interleaved"]
        )
        self.prefetch_policy = QtWidgets.QComboBox()
        self.prefetch_policy.addItems(["none", "sequential_next_tile"])
        for widget, name, accessible in (
            (self.queue_policy, "queuePolicy", "Queue policy"),
            (self.mapping_policy, "mappingPolicy", "Mapping policy"),
            (self.prefetch_policy, "prefetchPolicy", "Prefetch policy"),
        ):
            _prepare_widget(widget, name, accessible, accessible)
            self.tab_pages["Policies"].layout().addWidget(widget)
        self.apply_editor_button = QtWidgets.QPushButton("Apply settings")
        _prepare_widget(
            self.apply_editor_button,
            "applySettingsButton",
            "Apply settings",
            "Validate all workload, policy, and link settings atomically",
        )
        self.apply_editor_button.clicked.connect(self.apply_editor)
        self.tab_pages["Policies"].layout().addWidget(self.apply_editor_button)
        self.plugin_identity_summary = self._label(
            "Policies", "", "pluginIdentitySummary"
        )

        self.run_id = QtWidgets.QLineEdit("g09-structure-a")
        _prepare_widget(self.run_id, "runId", "Run ID", "Stable G08 run identifier")
        self.run_button = QtWidgets.QPushButton("Run")
        _prepare_widget(self.run_button, "runButton", "Run", "Start the selected run")
        self.stop_button = QtWidgets.QPushButton("Stop")
        _prepare_widget(self.stop_button, "stopButton", "Stop", "Cancel the active run")
        self.stop_button.setEnabled(False)
        self.run_button.clicked.connect(self.start_current_run)
        self.stop_button.clicked.connect(self.stop_active_run)
        run_layout = self.tab_pages["Run"].layout()
        run_layout.addWidget(self.run_id)
        run_layout.addWidget(self.run_button)
        run_layout.addWidget(self.stop_button)
        self.run_status = self._label("Run", "Idle", "runStatus")
        self.error_panel = self._label("Run", "", "errorPanel")
        self.error_panel.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            | QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

        self.sweep_plan = QtWidgets.QLineEdit(
            "configs/experiments/g08_cli_sweep.json"
        )
        self.sweep_resume = QtWidgets.QCheckBox("Resume")
        self.sweep_button = QtWidgets.QPushButton("Run sweep")
        for widget, name, accessible in (
            (self.sweep_plan, "sweepPlan", "Sweep plan"),
            (self.sweep_resume, "sweepResume", "Resume sweep"),
            (self.sweep_button, "sweepButton", "Run sweep"),
        ):
            _prepare_widget(widget, name, accessible, accessible)
            self.tab_pages["Sweep"].layout().addWidget(widget)
        self.sweep_button.clicked.connect(self.start_sweep)
        self.sweep_status = self._label("Sweep", "", "sweepSummary")

        self.metric_plot = MetricPlot()
        self.tab_pages["Results"].layout().addWidget(self.metric_plot)
        self.metric_table = QtWidgets.QPlainTextEdit()
        self.metric_table.setReadOnly(True)
        _prepare_widget(
            self.metric_table,
            "metricAccessibleTable",
            "Metric value table",
            "Accessible text for every plotted metric",
        )
        self.tab_pages["Results"].layout().addWidget(self.metric_table)
        self.comparison = self._label("Results", "", "comparisonSummary")
        self.result_run = QtWidgets.QLineEdit("g09-structure-d")
        self.result_load = QtWidgets.QPushButton("Load result")
        self.compare_runs = QtWidgets.QLineEdit(
            "g09-structure-a,g09-structure-d"
        )
        self.compare_button = QtWidgets.QPushButton("Compare")
        for widget, name, accessible in (
            (self.result_run, "resultRun", "Result run"),
            (self.result_load, "resultLoadButton", "Load result"),
            (self.compare_runs, "compareRuns", "Comparison runs"),
            (self.compare_button, "compareButton", "Compare runs"),
        ):
            _prepare_widget(widget, name, accessible, accessible)
            self.tab_pages["Results"].layout().addWidget(widget)
        self.result_load.clicked.connect(
            lambda: self.start_result_load(self.result_run.text())
        )
        self.compare_button.clicked.connect(self.start_compare)
        self.compare_table = QtWidgets.QTableWidget()
        self.compare_table.setObjectName("comparisonTable")
        self.compare_table.setAccessibleName("Sortable experiment comparison")
        self.compare_table.setToolTip(
            "Service rows and deltas with a labeled baseline"
        )
        self.compare_table.setSortingEnabled(True)
        self.tab_pages["Results"].layout().addWidget(self.compare_table)

        self.waveform_path = QtWidgets.QLineEdit(
            "results/runs/g04-memory-fpga/waveform.vcd"
        )
        _prepare_widget(
            self.waveform_path,
            "waveformPath",
            "Waveform path",
            "Project-relative VCD, FST, or GHW path",
        )
        self.tab_pages["Waveform"].layout().addWidget(self.waveform_path)
        self.waveform_button = QtWidgets.QPushButton("Open waveform")
        _prepare_widget(
            self.waveform_button,
            "waveformButton",
            "Open waveform",
            "Launch GTKWave without a shell",
        )
        self.waveform_button.clicked.connect(self.launch_waveform)
        self.tab_pages["Waveform"].layout().addWidget(self.waveform_button)
        self.waveform_dry_button = QtWidgets.QPushButton("Preview launch")
        _prepare_widget(
            self.waveform_dry_button,
            "waveformPreviewButton",
            "Preview waveform launch",
            "Validate the exact GTKWave launch record without launching",
        )
        self.waveform_dry_button.clicked.connect(self.dry_run_waveform)
        self.tab_pages["Waveform"].layout().addWidget(
            self.waveform_dry_button
        )
        self.waveform_status = self._label("Waveform", "", "waveformStatus")
        self.evidence_run = QtWidgets.QLineEdit("g09-structure-d")
        self.evidence_output = QtWidgets.QLineEdit(
            "results/workbench/exports/g09-structure-d"
        )
        self.evidence_button = QtWidgets.QPushButton("Export evidence")
        for widget, name, accessible in (
            (self.evidence_run, "evidenceRun", "Evidence run"),
            (self.evidence_output, "evidenceOutput", "Evidence destination"),
            (self.evidence_button, "evidenceButton", "Export evidence"),
        ):
            _prepare_widget(widget, name, accessible, accessible)
            self.tab_pages["Evidence"].layout().addWidget(widget)
        self.evidence_button.clicked.connect(self.start_evidence)
        self.evidence_summary = self._label(
            "Evidence", "", "evidenceSummary"
        )

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        _prepare_widget(self.log, "eventLog", "Service event log", "Ordered G08 service events")
        self.tab_pages["Logs"].layout().addWidget(self.log)
        self.configuration_controls = [
            self.new_button,
            self.workload,
            self.seed,
            self.repetitions,
            self.workload_k,
            self.workload_n,
            self.preset,
            self.link_width,
            self.link_clock,
            self.link_latency,
            self.link_fifo,
            self.credit_latency,
            self.crc_bytes,
            self.error_ppm,
            self.queue_policy,
            self.mapping_policy,
            self.prefetch_policy,
            self.apply_editor_button,
            self.run_id,
            self.sweep_plan,
            self.sweep_resume,
        ]
        self.busy_controls = self.configuration_controls + [
            self.environment_button,
            self.run_button,
            self.sweep_button,
            self.result_load,
            self.compare_button,
            self.waveform_button,
            self.waveform_dry_button,
            self.evidence_button,
        ]
        for widget in (
            self.seed,
            self.repetitions,
            self.workload_k,
            self.workload_n,
            self.link_clock,
            self.link_latency,
            self.link_fifo,
            self.credit_latency,
        ):
            widget.editingFinished.connect(self.apply_editor)
        for widget in (
            self.link_width,
            self.crc_bytes,
            self.queue_policy,
            self.mapping_policy,
            self.prefetch_policy,
        ):
            widget.currentTextChanged.connect(self.apply_editor)
        self.workload.currentTextChanged.connect(self.apply_workload)
        self.error_ppm.valueChanged.connect(self.apply_editor)
        labeled_controls = (
            ("Environment", "Presentation scale", self.scale),
            ("Workload", "Workload", self.workload),
            ("Workload", "Seed", self.seed),
            ("Workload", "Repetitions", self.repetitions),
            ("Workload", "K dimension", self.workload_k),
            ("Workload", "N dimension", self.workload_n),
            ("Architecture", "Architecture preset", self.preset),
            ("Architecture", "Channels", self.channels),
            ("Architecture", "Link count", self.link_count),
            ("Architecture", "Link width (bits)", self.link_width),
            ("Architecture", "Link clock (MHz)", self.link_clock),
            ("Architecture", "Fixed latency (cycles)", self.link_latency),
            ("Architecture", "FIFO depth", self.link_fifo),
            ("Architecture", "Credit return (cycles)", self.credit_latency),
            ("Architecture", "CRC bytes", self.crc_bytes),
            ("Architecture", "Error rate (ppm)", self.error_ppm),
            ("Policies", "Queue policy", self.queue_policy),
            ("Policies", "Mapping policy", self.mapping_policy),
            ("Policies", "Prefetch policy", self.prefetch_policy),
            ("Run", "Run ID", self.run_id),
            ("Sweep", "Plan", self.sweep_plan),
            ("Results", "Run to load", self.result_run),
            ("Results", "Runs to compare", self.compare_runs),
            ("Results", "Comparison table", self.compare_table),
            ("Waveform", "Waveform path", self.waveform_path),
            ("Evidence", "Run to export", self.evidence_run),
            ("Evidence", "Absent destination", self.evidence_output),
        )
        for tab, text, widget in labeled_controls:
            label = QtWidgets.QLabel(text)
            label.setObjectName(f"label{widget.objectName()}")
            label.setAccessibleName(text)
            label.setToolTip(widget.toolTip())
            label.setBuddy(widget)
            layout = self.tab_pages[tab].layout()
            layout.insertWidget(layout.indexOf(widget), label)
        for page in self.tab_pages.values():
            page.layout().addStretch(1)

    def new_configuration(self) -> None:
        candidate = preset_candidate(reference_config(self.root), "A")
        self._start_service(
            "inspect:new",
            lambda service: service.inspect(candidate),
            lambda inspected: self._config_completed(
                candidate, inspected, preset_index=0
            ),
        )

    def _config_completed(
        self,
        candidate: dict[str, Any],
        inspected: dict[str, Any],
        *,
        preset_index: int | None = None,
    ) -> None:
        self.config = candidate
        self.inspection = inspected
        if preset_index is not None:
            self.preset.blockSignals(True)
            self.preset.setCurrentIndex(preset_index)
            self.preset.blockSignals(False)
        self._sync_controls()
        self._show_preview()
        self.run_status.setText("Configuration valid")

    def apply_font_scale(self, value: str) -> None:
        percent = int(value.rstrip("%"))
        QtWidgets.QApplication.instance().setFont(
            QtGui.QFont("DejaVu Sans", 10 * percent // 100)
        )

    def _sync_controls(self) -> None:
        assert self.config is not None
        self.syncing_controls = True
        config = self.config
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(
            0 if config["architecture"]["structure"] == "A" else 1
        )
        self.preset.blockSignals(False)
        self.workload.setCurrentText(config["workload"]["name"])
        self.seed.setText(str(config["run"]["seed"]))
        self.repetitions.setText(str(config["run"]["repetitions"]))
        self.workload_k.setText(str(config["workload"]["k"]))
        self.workload_n.setText(str(config["workload"]["n"]))
        self.channels.setValue(config["memory"]["channels"])
        self.link_count.setValue(config["links"]["count"])
        self.link_width.setCurrentText(str(config["links"]["width_bits"]))
        self.link_clock.setText(
            str(1_000_000_000 // config["clocks"]["link"]["period_fs"])
        )
        self.link_latency.setText(
            str(config["links"]["fixed_latency_cycles"])
        )
        self.link_fifo.setText(str(config["links"]["fifo_depth"]))
        self.credit_latency.setText(
            str(config["links"]["credit_return_cycles"])
        )
        self.crc_bytes.setCurrentText(str(config["links"]["crc_bytes"]))
        self.error_ppm.setValue(config["links"]["error_rate_ppm"])
        self.queue_policy.setCurrentText(config["policies"]["queue"]["name"])
        self.mapping_policy.setCurrentText(
            config["policies"]["mapping"]["name"]
        )
        self.prefetch_policy.setCurrentText(
            config["policies"]["prefetch"]["name"]
        )
        self.workload_dimensions.setText(
            f"k={config['workload']['k']} n={config['workload']['n']} "
            f"dtype={config['workload']['dtype']}"
        )
        identities = [
            config["workload"],
            config["policies"]["queue"],
            config["policies"]["mapping"],
            config["policies"]["prefetch"],
        ]
        self.plugin_identity_summary.setText(
            "\n".join(
                f"{item['name']} api={item['api_version']} "
                f"implementation={item['implementation_version']}"
                for item in identities
            )
        )
        self.syncing_controls = False

    def apply_workload(self, name: str) -> None:
        if self.syncing_controls:
            return
        geometries = {
            "attention": (1024, 1152),
            "lm_head": (1152, 4096),
            "mlp": (1152, 6912),
        }
        k, n = geometries[name]
        self.syncing_controls = True
        self.workload_k.setText(str(k))
        self.workload_n.setText(str(n))
        self.syncing_controls = False
        self.apply_editor()

    def apply_editor(self) -> None:
        if self.syncing_controls:
            return
        assert self.config is not None
        integer_inputs = (
            self.seed,
            self.repetitions,
            self.workload_k,
            self.workload_n,
            self.link_clock,
            self.link_latency,
            self.link_fifo,
            self.credit_latency,
        )
        if any(not widget.hasAcceptableInput() for widget in integer_inputs):
            self.show_error(
                GuiError(
                    "GUI_CONFIG_INPUT",
                    "integer setting is outside its schema bounds",
                ).envelope()
            )
            self._sync_controls()
            return
        candidate = json.loads(json.dumps(self.config))
        name = self.workload.currentText()
        candidate["workload"]["name"] = name
        candidate["workload"]["k"] = int(self.workload_k.text())
        candidate["workload"]["n"] = int(self.workload_n.text())
        candidate["run"]["seed"] = int(self.seed.text())
        candidate["run"]["repetitions"] = int(self.repetitions.text())
        candidate["links"]["width_bits"] = int(
            self.link_width.currentText()
        )
        candidate["clocks"]["link"]["period_fs"] = (
            1_000_000_000 // int(self.link_clock.text())
        )
        candidate["clocks"]["link"]["source"] = (
            f"GUI {self.link_clock.text()} MHz"
        )
        candidate["links"]["fixed_latency_cycles"] = int(
            self.link_latency.text()
        )
        candidate["links"]["fifo_depth"] = int(self.link_fifo.text())
        candidate["links"]["credit_return_cycles"] = (
            int(self.credit_latency.text())
        )
        candidate["links"]["crc_bytes"] = int(self.crc_bytes.currentText())
        candidate["links"]["error_rate_ppm"] = self.error_ppm.value()
        candidate["policies"]["queue"]["name"] = (
            self.queue_policy.currentText()
        )
        candidate["policies"]["mapping"]["name"] = (
            self.mapping_policy.currentText()
        )
        candidate["policies"]["prefetch"]["name"] = (
            self.prefetch_policy.currentText()
        )
        self._start_service(
            "inspect:settings",
            lambda service: service.inspect(candidate),
            lambda inspected: self._config_completed(candidate, inspected),
        )

    @QtCore.Slot()
    def apply_selected_preset(self) -> None:
        if self.config is None:
            return
        structure = "A" if self.preset.currentIndex() == 0 else "D"
        candidate = preset_candidate(self.config, structure)
        index = self.preset.currentIndex()
        self._start_service(
            f"inspect:preset-{structure}",
            lambda service: service.inspect(candidate),
            lambda inspected: self._config_completed(
                candidate, inspected, preset_index=index
            ),
        )

    def _show_preview(self) -> None:
        assert self.inspection is not None
        resolved = self.inspection["resolved_config"]
        self.preview.setText(
            json.dumps(
                {
                    "structure": resolved["architecture"]["structure"],
                    "channels": resolved["memory"]["channels"],
                    "links": resolved["links"]["count"],
                },
                sort_keys=True,
            )
        )

    def start_current_run(self) -> None:
        assert self.config is not None
        self.start_run(self.config, self.run_id.text())

    def start_run(
        self,
        config: dict[str, Any],
        run_id: str,
        *,
        gate: SmokeGate | None = None,
    ) -> None:
        token = CancellationToken()
        self._start_service(
            run_id,
            lambda service: service.run(config, run_id, token),
            self._run_completed,
            gate=gate,
            token=token,
        )

    def _start_service(
        self,
        operation_id: str,
        action: Callable[[Workbench], dict[str, Any]],
        completed: Callable[[dict[str, Any]], None],
        *,
        gate: SmokeGate | None = None,
        token: CancellationToken | None = None,
    ) -> None:
        if self.worker_thread is not None:
            raise GuiError("GUI_BUSY", "one operation is already active")
        self.active_token = token
        self.active_gate = gate
        self.events = []
        self.last_result = None
        self.last_error = None
        self.unexpected_error = None
        self.run_finished.clear()
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(token is not None)
        self.run_status.setText(f"Running {operation_id}")
        for control in self.busy_controls:
            control.setEnabled(False)
        thread = QtCore.QThread(self)
        worker = ServiceWorker(
            self.root,
            operation_id,
            action,
            gate,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.execute)
        worker.event.connect(self._record_event)
        worker.completed.connect(self._completed)
        worker.failed.connect(self.show_error)
        worker.unexpected.connect(self._unexpected)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finished)
        thread.finished.connect(thread.deleteLater)
        self.worker_thread = thread
        self.worker = worker
        self.operation_completed = completed
        thread.start()

    @QtCore.Slot(object)
    def _record_event(self, row: dict[str, Any]) -> None:
        if (
            QtCore.QThread.currentThread()
            is not QtWidgets.QApplication.instance().thread()
        ):
            self.unexpected_error = {
                "schema_version": "varp.gui.error.v1",
                "status": "error",
                "error_code": "GUI_THREAD_AFFINITY",
                "message": "service event arrived off GUI thread",
            }
            return
        self.events.append(row)
        self.service_events.append(row)
        self.log.appendPlainText(json.dumps(row, sort_keys=True))

    @QtCore.Slot(object)
    def _completed(self, result: dict[str, Any]) -> None:
        self.last_result = result
        if self.operation_completed is not None:
            self.operation_completed(result)

    def _run_completed(self, result: dict[str, Any]) -> None:
        self.last_run_result = result
        self.run_status.setText(f"Completed {result['run_id']}")
        self.result_run.setText(result["run_id"])
        self.pending_auto_load = result["run_id"]

    @QtCore.Slot(object)
    def show_error(self, envelope: dict[str, Any]) -> None:
        self.last_error = envelope
        self.error_panel.setText(json.dumps(envelope, sort_keys=True))
        self.run_status.setText(
            f"Error {envelope.get('error_code', 'GUI_ERROR')}"
        )

    @QtCore.Slot(object)
    def _unexpected(self, envelope: dict[str, Any]) -> None:
        self.unexpected_error = envelope
        self.error_panel.setText(json.dumps(envelope, sort_keys=True))
        self.run_status.setText(
            f"Internal GUI failure: {envelope['message']}"
        )

    @QtCore.Slot()
    def _finished(self) -> None:
        self.run_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        for control in self.busy_controls:
            control.setEnabled(True)
        self.active_token = None
        self.active_gate = None
        self.worker_thread = None
        self.worker = None
        self.operation_completed = None
        if self.last_error is not None and self.config is not None:
            self._sync_controls()
        self.run_finished.set()
        pending = self.pending_auto_load
        self.pending_auto_load = None
        if pending is not None:
            QtCore.QTimer.singleShot(
                0, lambda run_id=pending: self.start_result_load(run_id)
            )

    @QtCore.Slot()
    def stop_active_run(self) -> None:
        if self.active_token is not None:
            self.active_token.cancel()
        if self.active_gate is not None:
            self.active_gate.release.set()

    def start_result_load(self, run_id: str) -> None:
        self._start_service(
            f"validate:{run_id}",
            lambda service: {
                "validation": service.validate(run_id),
                "loaded": load_metrics(run_id, root=self.root),
            },
            self._load_result_completed,
        )

    def _load_result_completed(
        self, result: dict[str, Any]
    ) -> None:
        loaded = result["loaded"]
        rows = loaded["metrics"]
        self.metric_plot.set_rows(rows)
        self.metric_table.setPlainText(
            "\n".join(
                f"{row['metric_name']}: {row['value'] or 'undefined'} "
                f"{row['unit']} [{row['evidence_type']}]"
                for row in rows
            )
            + "\n\nCounters:\n"
            + json.dumps(loaded["counters"], sort_keys=True)
        )
        self.tabs.setCurrentIndex(TABS.index("Results"))
        self.run_status.setText(
            f"Loaded {result['validation']['identity']}"
        )

    def _compare_completed(self, result: dict[str, Any]) -> None:
        view = comparison_view(result)
        self.comparison.setText(
            f"Baseline: {view.baseline}\n"
            + json.dumps(result["rows"], sort_keys=True)
        )
        self.compare_table.setSortingEnabled(False)
        self.compare_table.setColumnCount(len(result["columns"]))
        self.compare_table.setHorizontalHeaderLabels(result["columns"])
        self.compare_table.setRowCount(
            len(result["rows"]) + len(result["deltas"])
        )
        for row_index, row in enumerate(result["rows"]):
            for column_index, name in enumerate(result["columns"]):
                self.compare_table.setItem(
                    row_index,
                    column_index,
                    QtWidgets.QTableWidgetItem(str(row[name])),
                )
        offset = len(result["rows"])
        for delta_index, delta in enumerate(result["deltas"]):
            for column_index, name in enumerate(result["columns"]):
                if name == "run_id":
                    value = f"delta:{delta['run_id']}"
                else:
                    value = delta.get(name, "")
                self.compare_table.setItem(
                    offset + delta_index,
                    column_index,
                    QtWidgets.QTableWidgetItem(str(value)),
                )
        self.compare_table.setSortingEnabled(True)

    def start_compare(self) -> None:
        run_ids = [
            item.strip()
            for item in self.compare_runs.text().split(",")
            if item.strip()
        ]
        self._start_service(
            "compare:" + ",".join(sorted(run_ids)),
            lambda service: service.compare(run_ids),
            self._compare_completed,
        )

    def dry_run_waveform(self) -> dict[str, Any]:
        record = waveform_record(
            self.waveform_path.text(), root=self.root, dry_run=True
        )
        self.waveform_status.setText(json.dumps(record, sort_keys=True))
        return record

    def launch_waveform(self) -> None:
        try:
            record = waveform_record(
                self.waveform_path.text(), root=self.root, dry_run=False
            )
        except GuiError as error:
            self.show_error(error.envelope())
            return
        started = QtCore.QProcess.startDetached(
            record["program"], record["arguments"]
        )
        if isinstance(started, tuple):
            started = started[0]
        if not started:
            self.show_error(
                GuiError(
                    "GUI_TOOL_LAUNCH_FAILED", "gtkwave launch failed"
                ).envelope()
            )
            return
        self.waveform_status.setText(json.dumps(record, sort_keys=True))

    def start_sweep(self) -> None:
        token = CancellationToken()
        plan = Path(self.sweep_plan.text())
        resume = self.sweep_resume.isChecked()
        self._start_service(
            f"sweep:{plan.stem}",
            lambda service: service.sweep(plan, resume, token),
            self._sweep_completed,
            token=token,
        )

    def start_doctor(self) -> None:
        self._start_service(
            "doctor",
            lambda service: service.doctor(),
            self._doctor_completed,
        )

    def _doctor_completed(self, result: dict[str, Any]) -> None:
        self.environment_summary.setText(
            json.dumps(result, indent=2, sort_keys=True)
        )
        self.run_status.setText("Environment ready")

    def _sweep_completed(self, result: dict[str, Any]) -> None:
        self.sweep_status.setText(json.dumps(result, sort_keys=True))
        self.run_status.setText(f"Completed sweep {result['sweep_id']}")

    def start_evidence(self) -> None:
        run_id = self.evidence_run.text()
        try:
            destination = evidence_destination(
                self.evidence_output.text(), root=self.root
            )
            output = Path(destination.relative)
        except (OSError, ValueError) as error:
            self.show_error(
                GuiError("GUI_EVIDENCE_PATH", str(error)).envelope()
            )
            return
        self._start_service(
            f"evidence:{run_id}",
            lambda service: service.evidence(run_id, output),
            self._evidence_completed,
        )

    def _evidence_completed(self, result: dict[str, Any]) -> None:
        self.evidence_summary.setText(json.dumps(result, sort_keys=True))
        self.run_status.setText(f"Exported evidence {result['run_id']}")

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self.worker_thread is not None and self.worker_thread.isRunning():
            self.stop_active_run()
            deadline = QtCore.QDeadlineTimer(5000)
            while (
                self.worker_thread is not None
                and self.worker_thread.isRunning()
                and not deadline.hasExpired()
            ):
                QtCore.QCoreApplication.processEvents()
                self.worker_thread.wait(10)
            if self.worker_thread is not None and self.worker_thread.isRunning():
                event.ignore()
                return
        event.accept()


def create_application(arguments: list[str] | None = None) -> QtWidgets.QApplication:
    os.environ.setdefault("QT_STYLE_OVERRIDE", "Fusion")
    if sha256_file(FONT) != FONT_SHA256:
        raise RuntimeError("G09 font digest mismatch")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(arguments or [])
    app.setStyle("Fusion")
    font_id = QtGui.QFontDatabase.addApplicationFont(str(FONT))
    families = QtGui.QFontDatabase.applicationFontFamilies(font_id)
    if "DejaVu Sans" not in families:
        raise RuntimeError("G09 font substitution")
    app.setFont(QtGui.QFont("DejaVu Sans", 15))
    if QtGui.QFontInfo(app.font()).family() != "DejaVu Sans":
        raise RuntimeError("G09 font substitution")
    palette = QtGui.QPalette()
    palette.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor("#f8fafc"))
    palette.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor("#111827"))
    palette.setColor(QtGui.QPalette.ColorRole.Base, QtGui.QColor("#ffffff"))
    palette.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor("#111827"))
    palette.setColor(QtGui.QPalette.ColorRole.Button, QtGui.QColor("#dbeafe"))
    palette.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor("#111827"))
    palette.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor("#2563eb"))
    palette.setColor(
        QtGui.QPalette.ColorRole.HighlightedText, QtGui.QColor("#ffffff")
    )
    app.setPalette(palette)
    for effect in (
        QtCore.Qt.UIEffect.UI_AnimateCombo,
        QtCore.Qt.UIEffect.UI_AnimateMenu,
        QtCore.Qt.UIEffect.UI_FadeMenu,
        QtCore.Qt.UIEffect.UI_FadeTooltip,
    ):
        app.setEffectEnabled(effect, False)
    return app


def main() -> int:
    app = create_application(sys.argv)
    window = MainWindow()
    window.resize(1600, 1000)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
