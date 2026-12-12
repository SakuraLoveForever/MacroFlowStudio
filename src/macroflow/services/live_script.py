"""Reload saved actions at execution boundaries, retaining the last valid save."""
from pathlib import Path

from macroflow.core.storage import load_script


class LiveScriptActions:
    def __init__(self, path, *, changed=None, log=None):
        self.path = Path(path)
        self.changed = changed
        self.log = log
        self.stamp = None

    def __call__(self):
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp == self.stamp:
                return None
            self.stamp = stamp
            script = load_script(self.path)
        except (OSError, ValueError, TypeError) as exc:
            if self.log:
                self.log(f'脚本修改尚未有效保存，继续使用上一份有效参数：{type(exc).__name__}')
            return None
        if self.changed:
            self.changed(script)
        return script.actions
