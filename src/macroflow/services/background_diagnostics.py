"""Record terminal failures from service workers outside playback."""

from macroflow.core.run_diagnostics import error_details, save_execution_failure


def report_background_failure(service, exc):
    if isinstance(exc, InterruptedError):
        return
    try:
        failure = error_details(exc)
        failure.pop('error', None)
        save_execution_failure(service, [], failure)
    except Exception:
        # Diagnostics must preserve the service's existing failure handling.
        pass
