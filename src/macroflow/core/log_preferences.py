"""Log display preferences and retention cadence, using only the standard library."""
import time

LOG_LINE_LIMITS = (100, 500, 1000)
LOG_CLEANUP_DAYS = (1, 3, 7)


def log_preferences(settings):
    limit = settings.get('log_display_limit', 100)
    days = settings.get('log_cleanup_days', 3)
    return {
        'limit': limit if limit in LOG_LINE_LIMITS and type(limit) is int else 100,
        'cleanup_days': days if days in LOG_CLEANUP_DAYS and type(days) is int else 3,
        'autoscroll': bool(settings.get('log_auto_scroll', True)),
    }


def log_cleanup_due(settings, *, now=None):
    current = time.time() if now is None else now
    try:
        last = float(settings.get('log_last_cleanup_at', 0))
    except (TypeError, ValueError, OverflowError):
        last = 0
    return not 0 < last <= current or current - last >= log_preferences(settings)['cleanup_days'] * 86400
