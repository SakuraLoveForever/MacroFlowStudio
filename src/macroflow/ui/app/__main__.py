"""Entry point of the Qt client: Studio, Runner and the recovery watchdog."""
from __future__ import annotations

import multiprocessing
import sys
import traceback
from pathlib import Path

if __package__ in (None, ""):
    # 直接以脚本方式运行（看门狗重启）时，把 src/ 放进导入路径。
    _SRC_ROOT = Path(__file__).resolve().parents[3]
    if str(_SRC_ROOT) not in sys.path:
        sys.path.insert(0, str(_SRC_ROOT))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    if "--watchdog" in args:
        index = args.index("--watchdog")
        try:
            path = Path(args[index + 1])
            pid = int(args[index + 2])
        except (IndexError, ValueError):
            print("用法: --watchdog PATH PID", file=sys.stderr)
            return 2
        from macroflow.execution.recovery import run_watchdog

        run_watchdog(path, pid)
        return 0
    if "--private-mini" in args:
        index = args.index("--private-mini")
        try:
            port = int(args[index + 1])
            token = str(args[index + 2])
            owner_pid = int(args[index + 3])
        except (IndexError, ValueError):
            print("用法: --private-mini PORT TOKEN OWNER_PID", file=sys.stderr)
            return 2
        from macroflow.ui.qt.private_mini import run_private_mini

        return run_private_mini(port, token, owner_pid)

    from macroflow.core.client_mode import is_runner
    from macroflow.execution.workspace_instance import prepare_workspace, release_workspace

    prepare_workspace(args)
    try:
        from macroflow.ui.qt.startup import begin_startup

        application, progress = begin_startup(args)
        try:
            if is_runner(args):
                from macroflow.ui.qt import runner
                progress.complete('imports')
                return runner.run(args, startup=progress)
            from macroflow.ui.qt import app
            progress.complete('imports')
            return app.run(args, startup=progress)
        finally:
            progress.close()
    finally:
        release_workspace()



def _crash(exc: BaseException) -> None:
    from macroflow.core import storage

    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        target = Path(storage.BASE_DIR) / "crash.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError:
        pass
    print(text, file=sys.stderr)


if __name__ == "__main__":
    try:
        multiprocessing.freeze_support()
        if "--watchdog" in sys.argv or "--private-mini" in sys.argv:
            raise SystemExit(main())

        from macroflow.core.client_mode import is_runner
        from macroflow.core.native_crash_report import native_crash_report

        with native_crash_report('runner' if is_runner() else 'studio'):
            raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as error:  # keep the failure visible without Tk
        _crash(error)
        raise
