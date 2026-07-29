"""Thin command-line adapter for :mod:`varp.workbench`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from varp.workbench import Workbench, WorkbenchError
from varp.workbench_support import canonical_json


ROOT = Path(__file__).resolve().parents[2]
COMMANDS = (
    "doctor",
    "inspect",
    "run",
    "sweep",
    "validate",
    "compare",
    "report",
    "evidence",
    "reproduce",
)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        argv = sys.argv[1:]
        command = argv[0] if argv and argv[0] in COMMANDS else "doctor"
        raise WorkbenchError(
            command,
            "CLI_USAGE",
            "invalid command line",
            stage="parse",
            rerun=["python", "-m", "varp.cli", command],
        )


def _parser() -> _Parser:
    parser = _Parser(prog="python -m varp.cli", add_help=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor")
    doctor.add_argument("--json", action="store_true")

    inspect = subparsers.add_parser("inspect")
    inspect.add_argument("config", type=Path)
    inspect.add_argument("--json", action="store_true")

    run = subparsers.add_parser("run")
    run.add_argument("config", type=Path)
    run.add_argument("--run-id", required=True)
    run.add_argument("--json", action="store_true")

    sweep = subparsers.add_parser("sweep")
    sweep.add_argument("plan", type=Path)
    sweep.add_argument("--resume", action="store_true")
    sweep.add_argument("--json", action="store_true")

    validate = subparsers.add_parser("validate")
    validate.add_argument("target")
    validate.add_argument("--json", action="store_true")

    compare = subparsers.add_parser("compare")
    compare.add_argument("runs", nargs="+")
    compare.add_argument("--json", action="store_true")

    report = subparsers.add_parser("report")
    report.add_argument("run")
    report.add_argument("--output", type=Path)
    report.add_argument("--json", action="store_true")

    evidence = subparsers.add_parser("evidence")
    evidence.add_argument("run")
    evidence.add_argument("--output", type=Path, required=True)
    evidence.add_argument("--json", action="store_true")

    reproduce = subparsers.add_parser("reproduce")
    reproduce.add_argument("run")
    reproduce.add_argument("--json", action="store_true")
    return parser


def _human(result: dict[str, Any]) -> str:
    return "\n".join(
        f"{key}: {json.dumps(value, sort_keys=True, ensure_ascii=True)}"
        for key, value in result.items()
    )


def main(argv: list[str] | None = None) -> int:
    try:
        arguments = _parser().parse_args(argv)
        service = Workbench(ROOT)
        command = arguments.command
        if command == "doctor":
            result = service.doctor()
        elif command == "inspect":
            result = service.inspect(arguments.config)
        elif command == "run":
            result = service.run(arguments.config, arguments.run_id)
        elif command == "sweep":
            result = service.sweep(arguments.plan, arguments.resume)
        elif command == "validate":
            result = service.validate(arguments.target)
        elif command == "compare":
            result = service.compare(arguments.runs)
        elif command == "report":
            result = service.report(arguments.run, arguments.output)
        elif command == "evidence":
            result = service.evidence(arguments.run, arguments.output)
        elif command == "reproduce":
            result = service.reproduce(arguments.run)
        else:
            raise AssertionError(f"unhandled command: {command}")
        if arguments.json:
            sys.stdout.buffer.write(canonical_json(result))
        else:
            print(_human(result))
        return 0
    except WorkbenchError as error:
        sys.stderr.buffer.write(canonical_json(error.envelope()))
        return error.exit_code
    except Exception as error:
        command = (
            getattr(locals().get("arguments"), "command", None) or "doctor"
        )
        wrapped = WorkbenchError(
            command,
            "INTERNAL_ERROR",
            f"unexpected {type(error).__name__}",
            rerun=["python", "-m", "varp.cli", command],
        )
        sys.stderr.buffer.write(canonical_json(wrapped.envelope()))
        return wrapped.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
