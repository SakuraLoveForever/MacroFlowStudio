"""Run development contracts and the existing guarded unittest suite."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
QUICK_MODULES = ("tests.test_dev_validation", "tests.test_workflow_stateful")
RELATED_MODULES = (*QUICK_MODULES, "tests.test_workflow_run_state.WorkflowRunStateTests")


def environment() -> dict[str, str]:
    env = os.environ.copy()
    paths = [ROOT / ".tmp/dev-deps", ROOT / ".deps", ROOT / "src", ROOT]
    env["PYTHONPATH"] = os.pathsep.join([*(str(path) for path in paths), env.get("PYTHONPATH", "")])
    env["MACROFLOW_DISABLE_FEISHU"] = "1"
    env["HYPOTHESIS_STORAGE_DIRECTORY"] = str(ROOT / ".tmp/hypothesis")
    return env


def commands(mode: str, extra_modules: tuple[str, ...] = ()) -> list[tuple[str, list[str]]]:
    if extra_modules and mode != "related":
        raise ValueError("Explicit test modules require related mode")
    modules = {"quick": QUICK_MODULES, "related": RELATED_MODULES, "full": ()}[mode]
    modules = tuple(dict.fromkeys((*modules, *extra_modules)))
    return [
        ("imports", [sys.executable, "-c", "from importlinter.cli import lint_imports_command; lint_imports_command()", str(ROOT / ".importlinter"),
                     "--cache-dir", str(ROOT / ".tmp/import-linter-cache")]),
        ("tests", [sys.executable, str(ROOT / "tests/run_headless.py"), *modules]),
        ("compile", [sys.executable, "-m", "compileall", "-q", str(ROOT / "src"),
                     str(ROOT / "tools/dev_check.py"), str(ROOT / "tests/test_dev_validation.py"),
                     str(ROOT / "tests/test_workflow_stateful.py")]),
    ]


def run_stage(name: str, command: list[str], log: Path, timeout: float) -> dict:
    if name == "tests":
        # Dump the actual guarded runner's threads before the outer deadline kills it.
        # Parent and child share the monotonic clock: interpreter startup uses this budget.
        diagnostic_deadline = time.monotonic() + timeout * .9
        wrapper = ("import faulthandler, runpy, sys, time; "
                   f"remaining = {diagnostic_deadline!r} - time.monotonic(); "
                   "faulthandler.dump_traceback_later(remaining) if remaining > 0 else faulthandler.dump_traceback(); "
                   "sys.argv = sys.argv[1:]; "
                   "runpy.run_path(sys.argv[0], run_name='__main__')")
        command = [command[0], "-u", "-c", wrapper, *command[1:]]
    started = time.perf_counter()
    last_test = None
    with log.open("w", encoding="utf-8") as stream:
        stream.write(f"COMMAND: {subprocess.list2cmdline(command)}\n")
        stream.flush()
        try:
            result = subprocess.run(command, cwd=ROOT, env=environment(), stdout=stream,
                                    stderr=subprocess.STDOUT, timeout=timeout)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 124
            cases = re.findall(r"^(test_\S+ \([^\n]+?\))",
                               log.read_text(encoding="utf-8", errors="replace"), re.MULTILINE)
            if cases:
                last_test = cases[-1]
                stream.write(f"\nLAST TEST: {last_test}\n")
            stream.write(f"\nTIMEOUT after {timeout:g} seconds\n")
    elapsed = time.perf_counter() - started
    print(f"{name}: exit={code}, {elapsed:.3f}s, log={log}", flush=True)
    if last_test is not None:
        print(f"last test: {last_test}", flush=True)
    return {"stage": name, "command": command, "exit_code": code,
            "seconds": elapsed, "log": str(log)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("quick", "related", "full"), nargs="?", default="quick")
    parser.add_argument("modules", nargs="*", help="Additional unittest modules or test names (related mode only)")
    parser.add_argument("--timeout", type=float, default=180, help="Maximum seconds per stage (default: 180)")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.modules and args.mode != "related":
        parser.error("explicit test modules require related mode")
    folder = ROOT / ".tmp/test-logs"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    results = []
    for name, command in commands(args.mode, tuple(args.modules)):
        result = run_stage(name, command, folder / f"dev-check-{args.mode}-{stamp}-{name}.log", args.timeout)
        results.append(result)
        if result["exit_code"]:
            break
    report = folder / f"dev-check-{args.mode}-{stamp}.json"
    report.write_text(json.dumps({"mode": args.mode, "results": results}, indent=2), encoding="utf-8")
    print(f"report={report}", flush=True)
    return results[-1]["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
