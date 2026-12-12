"""只读观察 Unity 战斗端是怎么被拉起的：记录命令行、父进程、工作目录。

用法（手动进冒险房间之前启动，进房后等它自己结束）：

```powershell
$env:PYTHONPATH = "$PWD/.deps;$PWD/src;$PWD"
C:/Python313/python.exe -m tools.ssjj_unity_launch_probe --seconds 300
```

它不注入、不改任何东西，只轮询进程表；Ctrl+C 也能停。
所有新出现的进程都会记下来，重点看 name 含 ssjj / unity / battle 的那些。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import psutil

INTERESTING = ("ssjj", "unity", "battle", "microclient", "airlobby", "wdlauncher")


def _snapshot(process: psutil.Process) -> dict:
    info = {"pid": process.pid, "name": "", "created": None, "cmdline": None,
            "cwd": None, "parent": None, "parent_name": None, "exe": None}
    try:
        info["name"] = process.name()
        info["created"] = process.create_time()
    except (psutil.Error, OSError):
        pass
    for key, reader in (("cmdline", process.cmdline), ("cwd", process.cwd), ("exe", process.exe)):
        try:
            info[key] = reader()
        except (psutil.Error, OSError):
            pass
    try:
        parent = process.parent()
        if parent is not None:
            info["parent"] = parent.pid
            info["parent_name"] = parent.name()
    except (psutil.Error, OSError):
        pass
    return info


def _interesting(info: dict) -> bool:
    haystack = " ".join(str(info.get(key) or "") for key in ("name", "exe", "cmdline")).casefold()
    return any(token in haystack for token in INTERESTING)


def watch(output: Path, seconds: float) -> list[dict]:
    known = {process.pid for process in psutil.process_iter(["pid"])}
    records: list[dict] = []
    output.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for process in psutil.process_iter(["pid"]):
            if process.pid in known:
                continue
            known.add(process.pid)
            info = _snapshot(process)
            if not _interesting(info):
                continue
            records.append(info)
            with output.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(info, ensure_ascii=False) + "\n")
            print(" ".join(str(info.get(key) or "") for key in ("name", "parent_name")),
                  "→", info.get("cmdline"), flush=True)
        time.sleep(0.2)
    return records


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".tmp/test-logs/unity-launch.json"))
    parser.add_argument("--seconds", type=float, default=300.0, help="观察时长，默认 300 秒")
    options = parser.parse_args(argv)
    if options.output.exists():
        options.output.unlink()
    print(f"观察 {options.seconds:.0f} 秒：现在手动进冒险房间（能看到「主线关卡」再进关），等 Unity 出现…",
          flush=True)
    records = watch(options.output, options.seconds)
    print(f"共记录 {len(records)} 个相关进程，结果写入 {options.output}", flush=True)
    return 0 if records else 1


if __name__ == "__main__":
    raise SystemExit(main())