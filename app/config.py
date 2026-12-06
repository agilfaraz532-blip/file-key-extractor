"""Runtime settings, overridable through environment variables."""
import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# Hard cap from the challenge: at most 1000 files per request.
MAX_FILES = min(_int("MAX_FILES", 1000), 1000)
MAX_FILE_SIZE_MB = _int("MAX_FILE_SIZE_MB", 50)
MAX_TOTAL_SIZE_MB = _int("MAX_TOTAL_SIZE_MB", 1024)
MAX_KEYS = _int("MAX_KEYS", 20)
# Cap on matches returned per key per file, so one huge log can't blow up the response.
MAX_MATCHES_PER_KEY = _int("MAX_MATCHES_PER_KEY", 500)
# Worker processes used for parsing. Windows caps a process pool at 61.
WORKERS = max(1, min(_int("WORKERS", os.cpu_count() or 4), 61))
