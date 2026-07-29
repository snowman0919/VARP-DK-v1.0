# G09 GUI Research Workbench Contract

Status: locked before implementation  
Contract version: `1.0.0`

## Scope and claim boundary

G09 adds a PySide6 desktop presentation over the G08 `Workbench` service.
It must not reimplement research behavior, invoke `varp.cli`, parse CLI
stdout, or weaken any G08 source, validation, cancellation, publication, or
error rule. The CLI remains complete and usable when GUI packages or a
display server are absent.

G09 establishes GUI wiring, state transitions, plotting of already recorded
metrics, comparison, waveform launch intent, and evidence export. It does
not establish RTL execution, DRAM timing, bandwidth, latency, energy, model
quality, physical memory behavior, or an architecture winner.

## Reproducible GUI environment

The Linux x86-64 GUI environment uses CPython 3.11.9, PySide6 6.11.1, and a
separate hash-locked `configs/toolchains/requirements-gui.txt`. PySide6,
PySide6-Essentials, PySide6-Addons, and shiboken6 are all pinned to 6.11.1
with the accepted Linux x86-64 wheel digest. The normal bootstrap and
G00–G08 gates do not install GUI packages. `scripts/bootstrap_gui.py`
provisions them into the existing project-local `.venv` with binary-only,
hash-required, noninteractive pip.

`gui-doctor` reports exact Python, PySide6, Qt, platform plugin, display
presence, GTKWave availability/path, and G09 contract identity. Missing GUI
packages are a closed diagnostic result, not an import-time failure for
`varp`, `varp.cli`, or `varp.workbench`.

The headless gate sets `QT_QPA_PLATFORM=offscreen`. Qt documents `offscreen`
as a platform plugin, and the smoke result must observe that exact platform.

## Modules and dependency boundary

- `varp.gui_model` is importable without PySide6. It owns immutable view
  records, strict configuration edits, metric/report loading, comparison
  projection, waveform launch validation, and safe evidence destinations.
- `varp.gui` owns Qt widgets, workers, signals, and the executable entry
  point. It imports `Workbench`, `CancellationToken`, and `WorkbenchError`
  directly. It never imports `varp.cli` and never uses subprocess to call
  Python or the CLI.
- `varp.gui_smoke` drives the real widgets under the offscreen Qt platform.
- `varp.g09` produces and validates the clean-commit evidence bundle.

All service calls that may run work execute on one `QThread` worker.
Widgets are read or mutated only on the GUI thread. Worker-to-GUI
communication uses Qt signals containing plain Python dictionaries. Only
one service operation may be active. Closing the window while active first
cancels the token and waits for the worker.

## Main window and accessibility

The exact window title is `VARP Research Workbench — G09`. The main window
has these ten tabs in order:

1. Environment
2. Workload
3. Architecture
4. Policies
5. Run
6. Sweep
7. Results
8. Waveform
9. Evidence
10. Logs

Every interactive widget has a stable `objectName`, visible label,
accessible name, keyboard focus, and tooltip. Status is never communicated
by color alone. The base font can be scaled from 100% through 200%; the
locked presentation smoke uses 150%. The minimum logical window size is
1280×800, while layouts remain scrollable at that size.

## Configuration editor

`New configuration` loads the committed
`configs/examples/g08_reference.json` through `Workbench.inspect`, then
edits a private deep copy. Controls expose:

- workload name and seed;
- workload dimensions and repetitions;
- queue, mapper, prefetch, and workload plugin identities;
- channel count;
- link count, width, clock, latency, FIFO depth, credit latency, CRC bytes,
  and error injection.

Only keys already present in the locked G08 schema are editable. Numeric
widgets use schema bounds. A change immediately calls `Workbench.inspect`
on the in-memory dictionary and updates a canonical resolved-config preview.
Invalid edits retain the last valid configuration and show the complete
closed Workbench error envelope without a traceback.

The 1→4 demo is an atomic valid preset transition:

- Structure A: structure `A`, channels 1, links 0, memory-FPGA and link
  clocks inactive, prefetch `none`, double-buffer depth 0.
- Structure D: structure `D`, channels 4, links 2, both clocks active,
  prefetch `none`, double-buffer depth 0.

Both otherwise retain the committed reference config and must pass
`Workbench.inspect` before editor state changes. New configuration applies
Structure A; the demo then applies Structure D and observes preview 4.

## Run, stop, progress, and logs

Run accepts a valid G08 run ID and calls
`Workbench.run(config_dict, run_id, token)`. Stop calls `token.cancel()`;
it does not terminate a thread or process. During work, Run and configuration
controls are disabled, Stop is enabled, and progress is derived only from
the service event callback. Every event is appended in index order to Logs.

Terminal success displays the returned run ID and loads Results. Expected
failure displays exact command, stage, error code, message, log, rerun, and
exit code in a selectable error panel. No expected error prints a traceback
or modal dialog. Unexpected exceptions are labeled internal GUI failures
and fail the smoke gate.

## Results and plots

Results loads only a run accepted by `Workbench.validate`. It parses the
closed four-row `metrics.csv` and `counters.json` already validated by G08.
The plot is a deterministic Qt `QPainter` bar chart; no additional plotting
runtime is required. It has a title, labeled value/unit text, zero baseline,
direct value labels, a legend mapping evidence type, and an accessible text
table containing every plotted value. Null metric values are rendered as
`undefined`, never zero.

The locked reference plot includes request count, result count, trace bytes,
and result bytes. Plot data equals the CSV bytes; the GUI does not infer
timing, performance, or quality.

## Experiment comparison

Comparison requires at least two validated runs and calls
`Workbench.compare` directly. The exact returned columns, rows, and deltas
populate a sortable table. The baseline is `result["run_ids"][0]`, the
lexicographically first run selected by G08, and is visibly labeled.
Selection order never defines baseline. Sorting changes presentation only.
The GUI makes no winner claim and does not rank by an invented score.

## Sweep

Sweep selects a committed plan, calls `Workbench.sweep`, supports the same
cancellation token, and renders all returned status counts and current
version. Resume is an explicit checkbox passed as `resume=True`; it never
deletes or silently restarts a sweep.

## Waveform

The Waveform tab accepts only an existing, regular, nonsymlink,
project-relative `.vcd`, `.fst`, or `.ghw` file. It resolves GTKWave with
`shutil.which("gtkwave")`. The launch record is exactly:

```json
{"program":"gtkwave","arguments":["PROJECT_RELATIVE_WAVEFORM"]}
```

Interactive launch uses `QProcess.startDetached` with that program and one
argument. It does not use a shell. If GTKWave is absent, interactive launch
returns closed GUI error `GUI_TOOL_MISSING`, message
`gtkwave executable is unavailable`, and does not launch. Dry-run always
returns only literal program `gtkwave` and the relative argument. It neither
queries nor records host availability, so its bytes do not depend on host
installation.
Headless smoke verifies the record for
`results/runs/g04-memory-fpga/waveform.vcd` without launching.

## Evidence export

Evidence selects a validated run and an absent project-relative directory,
then calls `Workbench.evidence` directly. Existing destinations are rejected
without overwrite. The GUI displays the exact returned output, export
manifest digest, and checksum entry count. Exported scientific bytes are
owned and validated by G08; G09 adds no alternate exporter.

## Deterministic GUI smoke

Public targets are `make bootstrap-gui` (`scripts/bootstrap_gui.py`),
`make gui` (`python -m varp.gui`), `make gui-smoke`
(`python -m varp.gui_smoke`), `make record-g09`
(`python -m varp.g09 run`), and `make validate-g09`
(`python -m varp.g09 validate`).

The smoke instantiates the real `QApplication` and `MainWindow` under
`offscreen`, without calling the event loop indefinitely. It uses Qt test
events and bounded signal waits. Exact run IDs are `g09-structure-a`,
`g09-structure-d`, and `g09-stop-active`; exact export output is
`results/workbench/exports/g09-structure-d`. Public smoke requires
`results/workbench` to be absent or empty and otherwise fails closed with
`GUI_SMOKE_RESULT_ROOT_NOT_EMPTY`; it never deletes or overwrites any
managed artifact. Evidence production and replay each use a newly created
detached worktree whose result root is absent. It must:

1. observe all ten tabs, stable names, 1280×800 minimum, and 150% scale;
2. create a new configuration;
3. change channels 1→4 and observe resolved preview 4;
4. run Structure A as `g09-structure-a`;
5. apply Structure D and run `g09-structure-d`, observing ordered success
   progress for both;
6. start `g09-stop-active`, wait for its active worker event, click the real
   Stop button with `QTest.mouseClick`, assert that handler changes the same
   token from false to true, and observe terminal `RUN_CANCELED`; direct
   token pre-cancellation is forbidden;
7. load and render four metric rows and their accessible table;
8. compare the two successful runs, observe service order
   `["g09-structure-a","g09-structure-d"]`, and label the first baseline;
9. validate the exact host-independent GTKWave dry-run;
10. export `g09-structure-d` to the exact absent directory;
11. repeat export and display exact `EVIDENCE_DESTINATION_EXISTS`;
12. select Results, clear focus, drain events, and save the locked PNG.

The smoke also monkeypatches subprocess entry points to fail if GUI code
attempts to invoke `python`, `varp.cli`, or a shell. GTKWave dry-run is the
only launch record and performs no subprocess call.

The active Stop event callback has a smoke-only bounded `threading.Event`
gate after `trace/start`: the worker waits at most five seconds, the GUI
clicks Stop, and the callback releases only after observing that same token
canceled. Production GUI callbacks never wait.

Screenshot inputs are exact: `QT_QPA_PLATFORM=offscreen`,
`QT_STYLE_OVERRIDE=Fusion`, `QT_SCALE_FACTOR=1`, `QT_FONT_DPI=96`,
`LC_ALL=C`, Qt locale C, explicit Fusion light palette, disabled animations,
1600×1000 client size, Results selected, no focus, device-pixel ratio 1.
The application loads only committed `assets/fonts/DejaVuSans.ttf` through
`QFontDatabase.addApplicationFont`, rejects substitution, and verifies its
SHA-256 is `ae7b7855e115a5966d8b1b3f80f254ccc117ec86f9965e202ee2940453837280`.
Its license is committed beside it. The exact 10-point base font is scaled
to 15. Capture converts to `QImage.Format_ARGB32` and uses PNG
`QImageWriter`, quality 100, compression 9. Validation checks the font
digest, `C` locale availability, PNG signature, and 1600×1000 dimensions.

## G09 evidence gate

Exact evidence root `results/runs/g09-gui-workbench/` contains:

```text
checksums.sha256
claim_audit.md
clean_source_manifest.json
environment.json
gui_smoke.json
report.md
screenshot.png
service_events.jsonl
workbench_export/   (exact G08 export inventory)
workbench_run/      (exact G08 run inventory)
```

The recursive checksum covers every other regular file exactly once in
lexical order. Production runs from a clean detached worktree. It first
bootstraps core only, proves PySide6 absent, runs the full regression, and
imports `varp`, `varp.cli`, `varp.workbench`, and Qt-free `varp.gui_model`.
Then it installs the hash-locked GUI environment, runs GUI doctor, smoke,
and the regression again. The producer exits that worktree after copying
the bundle. Validation creates another fresh detached worktree at the exact
producer commit, repeats the sequence from an absent result root, and
byte-compares the complete evidence tree. Neither flow cleans a shared
result root.

`clean_source_manifest.json` exact fields are `schema_version,
producer_commit,g09_contract_version,g09_contract_sha256,
g08_contract_version,g08_contract_sha256,request_contract_version,
request_contract_sha256,inputs`. `environment.json` exact fields are
`schema_version,python,pyside6,qt,qpa_platform,style,locale,font_family,
font_point_size,font_sha256,device_pixel_ratio,core_tests,gui_tests`;
locked values include
`3.11.9,6.11.1,6.11.1,offscreen,Fusion,C,DejaVu Sans,15,1`.

`gui_smoke.json` exact fields are `schema_version,status,tabs,scale_percent,
minimum_size,presets,runs,stop,metrics,comparison,waveform,evidence,error,
screenshot`; every nested object is closed and records exact IDs, counts,
service schemas, hashes, paths, error envelope, and image dimensions/SHA.
`service_events.jsonl` rows have exact fields
`schema_version,run_id,event`. Successful runs have exact G08 event fields
and `source,config,plugins,trace,direct,replay,artifacts` start/pass pairs.
The canceled run is the exact prefix ending in one fail event with
`RUN_CANCELED`; the smoke record binds click, token transition, and terminal
envelope. No other row is allowed.

`report.md` deterministically renders producer commit, both test counts,
tabs, two runs, active stop, metrics, baseline, waveform dry-run, export and
screenshot digests, and claim boundary. `claim_audit.md` is byte-identical
to committed `docs/claim_audits/G09.md`.

The PNG is evidence of widget composition only. Its pixels are not
scientific evidence. The run and export retain their G08 provenance,
checksums, and claim boundary.

## Gate

G09 is complete only when:

- the G08 CLI and service regression remains green without GUI packages;
- the real offscreen PySide6 smoke passes;
- no GUI path shells out to the CLI;
- owner and independent reviewer accept contract and implementation;
- clean production and separate validation are byte-identical; and
- the evidence auditor accepts the committed bundle.
