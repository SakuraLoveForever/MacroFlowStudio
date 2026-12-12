"""Keep a local traceback when a native fault interrupts a MacroFlow process."""
from contextlib import contextmanager, suppress
from datetime import datetime
import faulthandler
import os
from pathlib import Path
import tempfile


@contextmanager
def native_crash_report(client: str):
    from . import storage

    directory = storage.BASE_DIR / 'logs' / 'crash'
    timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(
            dir=directory, prefix=f'{client}-{timestamp}-{os.getpid()}-', suffix='.log',
        )
    except OSError:
        # Diagnostics must not prevent MacroFlow from starting.
        yield
        return

    try:
        faulthandler.enable(fd, all_threads=True)
        try:
            yield
        finally:
            faulthandler.disable()
    finally:
        os.close(fd)
        path = Path(name)
        with suppress(OSError):
            if path.stat().st_size == 0:
                path.unlink()
