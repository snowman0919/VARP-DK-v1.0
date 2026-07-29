# G08 CLI Research Workbench Contract

Contract version: `1.0.0`

## Scope and claim boundary

G08 provides one thread-safe Python service and one thin CLI adapter for:

```text
doctor
inspect CONFIG
run CONFIG --run-id ID
sweep PLAN [--resume]
validate TARGET
compare RUN RUN [RUN ...]
report RUN [--output FILE]
evidence RUN --output DIRECTORY
reproduce RUN
```

The module entry point is `python -m varp.cli`; every command accepts
`--json`. G08 reference runs establish config/plugin binding, complete G07
request traces, and direct/replay integer correctness. They make no timing,
bandwidth, RTL-execution, physical-memory, energy, model-quality, or winner
claim.

## Shared service and cancellation API

`varp.workbench.Workbench(project_root, event_callback=None)` owns all
behavior. Its public methods and parameters are exactly:

```text
doctor() -> dict
inspect(config: Path | dict) -> dict
run(config: Path | dict, run_id: str,
    cancellation: CancellationToken | None = None) -> dict
sweep(plan: Path | dict, resume: bool = False,
      cancellation: CancellationToken | None = None) -> dict
validate(target: Path | str) -> dict
compare(runs: list[Path | str]) -> dict
report(run: Path | str, output: Path | None = None) -> dict
evidence(run: Path | str, output: Path) -> dict
reproduce(run: Path | str,
          cancellation: CancellationToken | None = None) -> dict
stop(token: CancellationToken) -> dict
```

This is the G09 GUI API; GUI code must not shell out. A token is thread-safe,
initially active, and has an idempotent `cancel()` operation. `stop` calls
it and returns exactly
`{"schema_version":"varp.workbench.stop.v1","command":"stop",
"status":"success","canceled":true}`. Run/reproduce check before every stage
and at least every 1024 requests; sweep checks between cases and passes the
token into a case.
Cancellation terminates with `RUN_CANCELED`, preserves a run failure attempt
when a valid run ID has been bound, and emits one terminal `fail` event.
Reproduce uses an internal `_run_with_context` entry point from the producer
archive. It accepts a `ProducerContext` only after the current validator has
verified the recorded 40-hex commit and every archive blob. This private
entry point skips `.git` discovery but performs every config/artifact gate;
ordinary public `run` cannot construct or accept a context.

Event indices reset to zero per operation. Events are canonical closed JSON
objects with exact fields:

```text
schema_version operation_id index command stage status message
```

`schema_version` is `varp.workbench.event.v1`; status is `start`, `pass`, or
`fail`. `operation_id` is deterministic:

```text
doctor
inspect:CONFIG_SHA256[:16]
run:RUN_ID
sweep:SWEEP_ID
validate:TARGET_ID_SHA256[:16]
compare:SHA256(canonical sorted run IDs)[:16]
report:RUN_ID
evidence:RUN_ID
reproduce:RUN_ID
```

Target identity is a validated run/export identity or canonical config
digest, never a path. `TARGET_ID_SHA256` is SHA-256 of canonical
`{"kind":TARGET_KIND,"identity":IDENTITY}`. Nested sweep runs retain their own run operation ID.
`stop` emits no progress event; it only changes its target token and returns.
Before identity exists, operation ID is
`pre:COMMAND:SHA256(SAFE_INPUT)[:16]`. SAFE_INPUT is exactly: `b"file\0"`
plus raw bytes for a readable Path; `b"path\0"` plus the exact UTF-8 path
argument otherwise; `b"argv\0"` plus NUL-separated exact UTF-8 argv for CLI
parse failure; or `b"api\0"` plus sorted compact ASCII JSON with
`allow_nan=true` for an API dict. API dict keys must be strings and values
must be JSON types; an unsupported API object uses the literal
`b"unsupported-api-input"`. A per-operation-ID mutex serializes identical
IDs, so their index-zero streams cannot interleave.
The callback dispatcher serializes delivery across threads, while indices
remain dense within an operation.

Every stage has one start followed by one pass/fail, in order, with no
nesting. Successful run stages are
`source,config,plugins,trace,direct,replay,artifacts`; atomic filesystem
publication deliberately has no retained event because its terminal truth
cannot be included in the bundle it publishes. A rename failure changes
staging into a failure attempt whose last event is a new `publish`
start/fail pair. Other commands use their command name as their stage.
Messages are exactly `start STAGE`, `pass STAGE`, or
`fail STAGE: ERROR_CODE`.

For a stage start, the event is persisted first and then delivered. If its
callback throws, the callback is disabled and a terminal
`fail ... CALLBACK_FAILED` is persisted without delivery. For a terminal
event, delivery occurs before persistence; if its callback throws, the pass
event is discarded, the callback is disabled, and a fail event is persisted
without delivery. Thus retained bytes always contain start followed by
exactly one terminal.
If the proposed terminal was already fail, callback failure replaces it;
the retained and raised error is `CALLBACK_FAILED`, which has precedence
over the original error.

All successful service returns are closed dictionaries containing
`schema_version`, `command`, `status="success"`, and the command-specific
fields defined below. CLI `--json` writes exactly that object as one
canonical line; successful JSON has no `exit_code` field.

Every report/evidence output path is project-relative, contains no `..`,
resolves below project root, and is not a symlink. Report output must be an
absent file; evidence output must be an absent directory path. No public
method returns or retains an outside-project path.

## Source, input, and config identity

Before `run`, `sweep`, or `reproduce`, the project Git worktree must have no
tracked, untracked, staged, or submodule change. `producer_commit` is the
full lowercase 40-hex HEAD commit and every relevant source/plugin/schema
blob is enumerated in a closed source manifest inside the run manifest.
Missing commit/blob or a symbolic ref is invalid.

The closure is not producer-selected. It is the exact lexical set of tracked
blobs at the producer commit consisting of fixed files
`CMakeLists.txt,Makefile,architecture.md,build.sbt,pyproject.toml` plus every
blob recursively under
`configs,docs/claim_audits,docs/decisions,docs/stage_reports,hw/src,native,
plugins,project,schemas,scripts,src,tests`. Validator independently rebuilds
that set with `git ls-tree` and rejects omissions or additions.
`.gitignore` is also a fixed file in this closure. Every closure entry is a
closed `path,mode,sha256` object reconstructed from `git ls-tree`; mode must
be `100644` or `100755`. Symlinks, submodule gitlinks, and any other mode are
rejected, including under source, plugin, config, and schema roots.

G08 adds `results/workbench/` to `.gitignore`. The clean-source check uses
normal Git ignored-file semantics, so managed runs, locks, failures, sweeps,
and exports never dirty the source worktree; no other untracked file is
excluded.

CLI CONFIG and PLAN paths must be project-relative regular files with no
`..` and resolve below project root. Run/sweep additionally require
`git ls-files --error-unmatch` and producer `git ls-tree` mode `100644` or
`100755`; ignored/untracked files and mode-120000 symlinks are rejected.
Every plan `base_config` obeys the same rule. Inspect may read an untracked
project-relative config because it performs no durable write, but it uses
`lstat` to require a nonsymlink regular file below root and still applies
every parse/schema/plugin/profile gate. Dict inputs from
the shared API need not have an original path. Every accepted input is
canonicalized and retained as `config.input.json`; that retained content is
the reproduce input. `config_source` in a run is the path-independent locked
value `canonical_input`. Reproduce never depends on the original CONFIG
path.

The existing experiment contract remains authoritative. Input JSON rejects
duplicate keys, NaN, and Infinity, then uses `resolve_experiment_input`,
`validate_experiment`, and exact plugin registry validation. In particular
`memory.config_path` is repository-relative, as required by the existing
contract; it is not relative to the config file directory.

Canonical JSON is sorted-key, compact-separator, ASCII-escaped UTF-8 with no
non-finite values and one LF. `config_input_sha256` hashes canonical raw
input. `config_sha256` hashes canonical resolved config. The semantic run
invocation is exactly:

```text
{"command":"run","config_sha256":DIGEST,"run_id":ID}
```

It is independent of input path spelling.

G08 accepts only the exact G07 profiles:

| name | K | N | batch | dtype | element bytes | tile K | tile N | request bytes |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| attention | 1024 | 1152 | 1 | int8 | 1 | 16 | 4 | 128 |
| lm_head | 1152 | 4096 | 1 | int8 | 1 | 16 | 4 | 128 |
| mlp | 1152 | 6912 | 1 | int8 | 1 | 16 | 4 | 128 |

Any geometry mismatch is `CONFIG_UNSUPPORTED`, even if the general
experiment schema accepts it.

## Run state machine and paths

Run IDs match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`. An invalid ID is rejected
before filesystem use and has `log=null`.

Sidecar locks are outside publish targets:

```text
results/workbench/.locks/runs/ID.lock
results/workbench/.locks/failures/ID.lock
```

Lock acquisition has a 30-second timeout. A timeout returns `LOCK_TIMEOUT`
with `log=null`; it cannot allocate a failure attempt without owning the
failure lock.

The global acquisition order is sweep, run, then failure; a standalone run
acquires run then failure. All locks in one operation share the same
30-second deadline and are retained until that operation's state transition
is published.

After both run locks are held, the first accepted attempt creates immutable
`results/workbench/bindings/ID.json`, atomically, with exact fields
`schema_version,run_id,config_sha256,invocation_sha256`. The binding survives
failure. A later different invocation is `RUN_ID_COLLISION`; a same
invocation may retry.

Before staging is created, an attempt is durably reserved by atomically
publishing and fsyncing immutable
`results/workbench/reservations/ID/ATTEMPT.json`. Its exact fields are
`schema_version,run_id,attempt,invocation_sha256,owner_kind,owner_id`;
`owner_kind` is `standalone` or `sweep`, and `owner_id` is null or the sweep
case ID respectively. `ATTEMPT` is the next zero-padded eight-digit ordinal,
defined as one plus the maximum existing reservation ordinal, or
`00000000` when none exists. Reservation files are never deleted. Staging,
published failures, and a sweep's non-null `run_attempt` must each have the
exact matching reservation; therefore a crash cannot lose or reuse an
ordinal.

Work happens at
`results/workbench/.staging/runs/ID.ATTEMPT/`.
Successful artifacts are fully validated and renamed atomically to
`results/workbench/runs/ID/`. A same-invocation existing run is returned
idempotently only after full independent validation. Corruption is
`EXISTING_RUN_INVALID`, never success.

On execution/config/cancellation failure after binding, staging is atomically
renamed to:

```text
results/workbench/failures/ID/ATTEMPT/
```

Its exact files are `config.input.json` when parsing succeeded,
`error.json`, and `events.jsonl`. `error.json` is the exact error envelope
defined below. Interrupted staging found on the next lock acquisition is
moved to the same failure root with `PROCESS_INTERRUPTED`; ordinals are
never reused. Recovery first closes the event stream: if the last event is
an open stage start it appends fail for that same stage; if no stage is open
it appends `recovery` start/fail. Both use `PROCESS_INTERRUPTED`, without
callback delivery. A rename failure instead appends `publish` start/fail.
The error envelope stage equals the appended fail stage. Failures before a
valid ID and lock, and non-run command failures, are not retained and use
`log=null`.

## Exact successful run inventory

The exact run inventory is:

```text
checksums.sha256
config.input.json
config.resolved.json
correctness.json
counters.json
events.jsonl
manifest.json
metrics.csv
raw_events.csv
report.md
request.trace.bin
result.i32le.bin
```

`manifest.json` is canonical, closed, and has exact top-level fields:

```text
schema_version run_id status config_source config_input_sha256 config_sha256
seed producer_commit g08_contract_version g08_contract_sha256
request_contract_version request_contract_sha256 source_inputs plugins
invocation files
```

Locked values include `schema_version="varp.workbench.run.v1"` and
`status="succeeded"`. `source_inputs` is a lexically sorted array of closed
`path,mode,sha256` objects verified against producer blobs. `plugins` is ordered
`workload,queue,mapping,prefetch`; each closed object has
`kind,name,api_version,implementation_version,manifest_sha256`.
`invocation` is the semantic object above.

`files` is a lexically sorted array of closed `path,byte_count,sha256`
objects for exactly these ten paths:

```text
config.input.json config.resolved.json correctness.json counters.json
events.jsonl metrics.csv raw_events.csv report.md request.trace.bin
result.i32le.bin
```

It excludes manifest and checksum, preventing a hash cycle.
`checksums.sha256` covers every other regular file, including manifest,
exactly once; lines are lowercase SHA-256, two spaces, relative POSIX path,
LF, in lexical order, with no self-entry.

`counters.json` is canonical and exactly:

```text
schema_version request_count tagged_bytes contributed_bytes result_count
direct_replay_equal
```

with schema `varp.workbench.counters.v1`.
`correctness.json` is exactly:

```text
schema_version trace_sha256 direct_result_sha256 replay_result_sha256
records unique_records tagged_bytes contributed_bytes agreement
```

with schema `varp.workbench.correctness.v1`.

`raw_events.csv` is a G08 request ledger, not RawEventV1. It is UTF-8/LF
with header:

```text
request_id,sequence_id,address_bytes,length_bytes,tile_id,burst_index,burst_count,flags,data_tag
```

Rows are sequential request-ID order; integers are unsigned decimal except
`data_tag`, which is exactly 16 lowercase hexadecimal digits.

`metrics.csv` is UTF-8/LF with header
`metric_name,value,unit,evidence_type` and four rows in this exact template:

```text
request_count,{REQUEST_COUNT},count,measured
trace_bytes,{TRACE_BYTES},bytes,measured
result_count,{RESULT_COUNT},count,reference
result_bytes,{RESULT_BYTES},bytes,reference
```

Placeholders are unsigned decimal integers. No other metric is allowed.

`events.jsonl` is the exact canonical successful run event stream.
`request.trace.bin` is the complete sequential G07 40-byte trace.
`result.i32le.bin` is the direct result, accepted only if independent replay
is byte-identical. `report.md` is deterministically regenerated from the
other files and repeats the no-performance claim.

## Inspect, validate, compare, and report returns

- `run` returns exactly schema `varp.workbench.run-result.v1`,
  command/status, `run_id`, project-relative `root`, `manifest_sha256`, and
  `idempotent` boolean.
- `doctor` returns schema `varp.workbench.doctor.v1`, command/status,
  existing strict doctor payload, writable-result-root boolean, G08
  contract identity, Request identity, and sorted plugin identities.
- `inspect` returns schema `varp.workbench.inspect.v1`, command/status,
  config input/resolved hashes, canonical resolved config, ordered plugins,
  workload profile/counts, exact run inventory, and excluded claims. It
  performs no write.
- `validate` returns schema `varp.workbench.validate.v1`, command/status,
  `target_kind` (`config`, `run`, or `export`), target identity, checks
  array of closed `name,status` objects, and `valid=true`. Run validation
  reconstructs every manifest/CSV/JSON/hash field and independently
  replays the trace.
- `compare` returns schema `varp.workbench.compare.v1`, command/status,
  ordered run IDs, columns, rows, and deltas. Runs are sorted by run ID.
  Columns are config/workload/plugin/result identities plus the four
  descriptive metrics. Deltas are exact integer byte/count differences
  from the first run. Fewer than two runs is `COMPARE_ARITY`.
- `report` returns schema `varp.workbench.report.v1`, command/status, run ID,
  report SHA, and optional project-relative output. It validates, regenerates
  and byte-compares before an optional atomic copy.
- `evidence` returns exactly schema `varp.workbench.evidence.v1`,
  command/status, run ID, project-relative output, export manifest SHA,
  checksum entry count, and `exported=true`.
- `reproduce` returns exactly schema `varp.workbench.reproduce.v1`,
  command/status, run ID, producer commit, lexically ordered compared paths,
  and `reproduced=true`.

All return dictionaries are checked against exact key sets in tests.

## Sweep and resume

G08 consumes the existing closed `experiment_plan.schema.json`; it does not
invent another matrix schema. `base_config` is project-relative. Cases are
the Cartesian product of factors, then seeds, then repetition indices
`0..base.run.repetitions-1`. `expected_case_count` must equal that product
and the G08 cap is 256.

Factor JSON pointers use RFC 6901 decoding. They must be unique, point to an
existing scalar leaf below an allowed schema prefix, and have no
ancestor/descendant overlap. Each values array has canonical-JSON-unique
values of the same JSON type as the original leaf; booleans and integers are
distinct. Factors are applied in decoded-pointer lexical order; values keep
plan order. A case `assignment` is a pointer-lexically-ordered array of
closed `json_pointer,value` objects.

For each attempted input, set the plan seed in `/run/seed` after factors and
set repetitions to one. The full case ID is:

```text
SHA-256(canonical {"config":attempted_config,"repetition":index,
                   "schema_fingerprint":REQUEST_SHA})
```

Its run ID is `s-` plus the first 32 hex digits. A truncated collision is
rejected. Invalid resolved configs keep the same full case ID, status
`invalid_config`, error envelope, and are never passed to `run`.

Sweep ID is `experiment_id`; its sidecar lock is
`results/workbench/.locks/sweeps/ID.lock`. The immutable binding records
exact fields `schema_version,sweep_id,plan_sha256,producer_commit,
g08_contract_sha256,request_contract_version,request_contract_sha256,
plan_path,base_config_path,base_config_blob_sha256,base_config_input_sha256,
source_inputs_sha256`. Resume requires exact binding equality, including the
same producer commit; a sweep never mixes source commits. G08 requires
`max_concurrency=1`; a larger accepted schema value is `PLAN_UNSUPPORTED`.
Both existing stop policies are supported.
`plan_path` is the committed project-relative source path for a CLI-origin
plan and null for an API dictionary.

Exact root `results/workbench/sweeps/ID/` is versioned:

```text
plan.json
binding.json
base_config.input.json
CURRENT
snapshots/VERSION/attempts.jsonl
snapshots/VERSION/cases.jsonl
snapshots/VERSION/state.json
snapshots/VERSION/summary.json
snapshots/VERSION/checksums.sha256
```

Versions are zero-padded eight-digit ordinals; `CURRENT` is exactly that
ordinal plus LF. Each snapshot is immutable. `state.json` binds schema,
version, nullable parent version, plan SHA, binding SHA, base-config SHA,
attempts SHA, cases SHA, and summary SHA. Its checksum covers the other four snapshot files
including state, excludes itself, and uses lexical format. `plan.json` and
`binding.json` and `base_config.input.json` are immutable and their hashes
are checked through every state. Pending/retry attempted configs are always
re-expanded from these retained bytes and plan under the bound producer
context, never from the current checkout.

`cases.jsonl` contains every case in expansion ordinal order. Each canonical
closed object has:

```text
schema_version case_id run_id ordinal assignment seed repetition status
attempts run_attempt attempted_config_sha256 config_sha256 run_path
failure_path error
```

`attempted_config_sha256` is always a 64-hex digest. `config_sha256` is null
for invalid configs and 64-hex otherwise. Run/failure paths are
project-relative or null. `run_attempt` is an eight-digit physical run
attempt ordinal while running or after any reservation, including synthetic
crash recovery, and null only for pending, invalid, skipped, pre-run
cancellation, or idempotent reuse of an already valid published run.
`error` is null on pending/running/succeeded and
otherwise is the complete closed Workbench error envelope. Status is
`pending`, `running`, `invalid_config`, `execution_failed`, `canceled`,
`succeeded`, or `skipped`.

`attempts.jsonl` is append-only across versions. Each closed record has
`schema_version,attempt,case_id,run_attempt,status,run_path,failure_path,
error,digest`.
It contains terminal attempts only, never a running marker. `attempt` is the
zero-based logical attempt number for that case. `digest` is SHA-256 of the
canonical record with the digest field omitted. Case `attempts` is the exact
number of terminal records, except while running it is that number plus one.
Summary is deterministically derived and contains all seven status counts;
it is never authoritative.
Terminal attempt status is one of `invalid_config,execution_failed,canceled,
succeeded`; an invalid config creates a terminal attempt without invoking
run, while skipped creates no attempt.

The complete initial root, including snapshot 00000000 with every case
pending and no attempts, is built and validated in a sibling directory and
atomically renamed. Interrupted initial staging moves to the sweep failure
area; a partial published root is impossible. For each
transition, the service builds and validates a complete next snapshot in a
sibling staging directory, fsyncs it, renames it to `snapshots/NEXT`, then
atomically replaces `CURRENT`. Old versions remain immutable. A crash before
snapshot rename leaves only staging, which is moved to a failure area. A
crash after snapshot rename but before CURRENT update leaves exactly one
valid next version whose parent is CURRENT; recovery validates and adopts
it. Multiple, invalid, or noncontiguous orphan versions are rejected.

For a valid case the sweep acquires the run and failure locks in the global
order. It first checks for a fully valid same-invocation published run. If
one exists, it publishes a succeeded terminal attempt with `run_attempt=null`
and the existing `run_path`; this idempotent reuse creates no reservation or
physical attempt. Otherwise it durably publishes the reservation marker
before creating staging or publishing sweep state, then publishes the
running snapshot with that `run_attempt` before invoking the internal run
executor while retaining lock ownership. This is the
logical-to-physical attempt binding.

If CURRENT itself contains a running case after a process crash, recovery
reconciles it before normal resume. While holding the sweep lock, recovery
must reacquire that case's run and failure locks in the same global order
and within the same 30-second deadline before reading or changing any run
staging, failure, reservation, or sweep snapshot. On timeout it returns
`LOCK_TIMEOUT` and leaves CURRENT unchanged. It verifies the exact
reservation bound by the running snapshot. A fully valid published run
finalizes a succeeded terminal attempt while preserving the reserved
`run_attempt`. Otherwise it checks, in order: the exact validated retained
failure at `failures/RUN_ID/RUN_ATTEMPT`; the exact matching staging
directory, which it closes and moves as `PROCESS_INTERRUPTED`; or neither,
in which case it creates a synthetic log-null `PROCESS_INTERRUPTED` sweep
attempt with that same non-null `run_attempt`. An adopted `RUN_CANCELED`
failure yields canceled; every other failure yields execution_failed. This
consumes the running logical attempt and its reservation exactly once; it
never allocates a replacement ordinal.

With `continue_on_failure`, all cases are visited. With
`stop_on_first_failure`, `invalid_config`, `execution_failed`, or `canceled`
is the stopping failure and every later pending case becomes `skipped` in
the same next snapshot without an attempt. A skipped case has the exact
`CASE_SKIPPED` envelope, stage `sweep`, message `skipped after CASE_ID`,
null log, sweep-resume rerun argv, and exit 4. Cancellation of the sweep
token overrides both stop policies. If observed inside a run, the active
case becomes canceled. If observed before the first case or between cases,
the next pending case receives a terminal log-null `RUN_CANCELED` attempt
with null `run_attempt` without invoking run. Every later pending case
becomes skipped, and sweep returns immediately without invoking another run
with that token. If cancellation is first observed between cases when no
pending case remains and all cases are terminal, completion wins: no
snapshot is changed and sweep returns normal success.

`--resume` requires the same plan digest. It fully validates succeeded runs
and skips them; `invalid_config` is terminal; `execution_failed` and
`canceled` receive a new append-only attempt; pending cases execute normally;
running is first reconciled by the crash rule above. A skipped case is resumed only
with a fresh active token and after its earlier execution/cancellation
blocker succeeds; a
terminal invalid-config blocker keeps later cases skipped. Without
`--resume`, an existing sweep is `SWEEP_EXISTS`. Sweep returns schema
`varp.workbench.sweep.v1`, command/status, sweep ID/plan digest, total, all
seven status counts, root, current version, and resumed boolean.

## Evidence export and reproduce

Evidence export requires an absent destination; empty and nonempty existing
destinations are both `EVIDENCE_DESTINATION_EXISTS`. It copies a fully
validated run into a sibling staging directory, removes the run checksum,
adds canonical `export.json`, writes a new checksum, validates, then atomically
renames. A failed staging directory is moved under
`results/workbench/export_failures/` by content digest; retrying the original
absent destination remains possible.

Export inventory is the 11 non-checksum run files plus `export.json` and
`checksums.sha256`. `export.json` has exact fields
`schema_version,run_id,source_inputs_sha256,producer_commit,
g08_contract_version,g08_contract_sha256,files`; files lists the 11 copied
non-checksum run files as closed path/byte_count/SHA objects.
`source_inputs_sha256` hashes the canonical source_inputs array from the run
manifest. The export checksum covers all other 12 files including
`export.json`, excludes itself, and uses the same lexical format.

Reproduce validates the run, extracts its full producer commit with
`git archive`, verifies source inputs, uses retained `config.input.json` as
the clean input, runs into a temporary result root, and compares all 12 run
files byte-for-byte with no normalization; retained artifacts contain no
absolute run root. No original path or current checkout implementation is
used.
Return schema is `varp.workbench.reproduce.v1` with command/status, run ID,
producer commit, compared paths, and `reproduced=true`.

## Error contract

`WorkbenchError` fields are exactly
`command,stage,error_code,message,log,rerun,exit_code`.
Expected errors never print a traceback. CLI uses a custom parser so errors
before `--json` recognition still produce the same canonical stderr object:

```text
schema_version status command stage error_code message log rerun
```

Schema is `varp.workbench.error.v1`, status is `error`. `rerun` is an argv
array beginning `python,-m,varp.cli`; it contains project-relative paths and
semantic options only, never temp roots or absolute paths. For invalid
arguments it uses placeholders such as `CONFIG` rather than unsafe input.
For CLI-origin config and plan inputs it uses their committed
project-relative paths. For an API dictionary, which has no committed path,
it uses the literal `CONFIG` or `PLAN` placeholder; that value is a safe
remediation template and is intentionally not directly executable. A
`CASE_SKIPPED` rerun uses the sweep binding's non-null `plan_path`, or the
literal `PLAN` placeholder for an API-origin sweep.
If `log` is non-null, it is project-relative and its `error.json` equals the
stderr object exactly. No credentials, object addresses, temp paths, or host
absolute paths occur.

Locked mappings are:

| Error code | Stage | Exit |
|---|---|---:|
| CLI_USAGE | parse | 2 |
| CONFIG_PARSE, CONFIG_SCHEMA, CONFIG_PLUGIN, CONFIG_UNSUPPORTED | config | 3 |
| PLAN_PARSE, PLAN_SCHEMA, PLAN_UNSUPPORTED | sweep | 3 |
| RUN_ID_INVALID | parse | 2 |
| SOURCE_DIRTY, SOURCE_COMMIT, SOURCE_BLOB | source | 4 |
| LOCK_TIMEOUT, RUN_ID_COLLISION, RUN_CANCELED, CALLBACK_FAILED | source/current stage | 4 |
| PROCESS_INTERRUPTED | open stage or recovery | 4 |
| SWEEP_EXISTS, SWEEP_PLAN_COLLISION, SWEEP_CASE_COLLISION, CASE_SKIPPED | sweep | 4 |
| CHECKSUM_MISMATCH, MANIFEST_MISMATCH, EXISTING_RUN_INVALID | validate | 5 |
| COMPARE_ARITY, COMPARE_INVALID, REPRODUCE_MISMATCH | compare/reproduce | 5 |
| REPORT_MISMATCH, REPORT_OUTPUT_EXISTS | report | 6 |
| EVIDENCE_DESTINATION_EXISTS, EVIDENCE_EXPORT_FAILED | evidence | 6 |
| INTERNAL_ERROR | current stage | 4 |

Config library exceptions are translated to the most specific config code.
Unexpected exceptions become `INTERNAL_ERROR`, stage current, exit 4, and
are retained only if a valid bound run attempt owns staging.

## G08 evidence gate

Locked fixtures are committed config `configs/examples/g08_reference.json`
(attention profile, seed 7, repetitions 1), run ID `g08-reference`, and plan
`configs/experiments/g08_cli_sweep.json`. The plan has factors
`/links/crc_bytes=[0,4]` and `/workload/n=[1152,1153]`, seed 7, producing
two successful and two terminal `invalid_config` cases under
`max_concurrency=1` and `continue_on_failure`; resume skips all four and
adds no attempt.

Exact evidence root `results/runs/g08-cli-workbench/` contains:

```text
checksums.sha256
claim_audit.md
clean_source_manifest.json
commands/errors.jsonl
commands/success.jsonl
environment.json
matrix.json
report.md
workbench_export/   (exact export inventory)
workbench_run/      (exact run inventory)
workbench_sweep/    (exact sweep inventory)
```

The recursive checksum covers every other regular file exactly once in
lexical order. Command logs contain all nine service and CLI success paths
and locked failures for usage, duplicate key, NaN, schema, plugin,
unsupported geometry, invalid ID, collision, corrupted trace, corrupted
checksum, compare arity, existing evidence destination, cancellation, and
reproduction mismatch. Every error is checked for exact stage/code/exit/log/
rerun and safe paths.

Production and validation run from the clean producer commit. To exercise
public CLI source checks, the validator creates a temporary detached Git
worktree at the exact commit, not a plain archive. It runs the locked
bootstrap there to provision the ignored project-local `.venv` and pinned
DRAMsim3 checkout, verifies the DRAM commit and base INI SHA, then runs all
nine public CLI paths. The full Python regression may receive the same
verified DRAM root for the legacy G06 fixture. Archive-only reproduce is
tested separately through the private verified ProducerContext path.
Validator reruns the command matrix, validates exact inventories/schemas,
and compares the reference run, sweep, export, and reports byte-for-byte.
