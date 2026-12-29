"""Emit a fixed failure class through quiet.sh's public descriptor, then fail."""
import os
from pathlib import Path
from urllib.error import HTTPError


def failure_code(exc):
    if isinstance(exc, HTTPError):
        return {403: "HTTP_403", 429: "HTTP_429"}.get(exc.code, "HTTP_OTHER")
    if isinstance(exc, UnicodeError):
        return "DECODE"
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, OSError):
        return "IO"
    if isinstance(exc, ValueError):
        return {
            "oversized response": "SIZE",
            "missing tournament listing": "LISTING",
            "unexpected tournament": "SOURCE",
            "invalid private preview template": "TEMPLATE",
            "official result changed": "FINAL_CONFLICT",
        }.get(str(exc), "VALIDATION")
    return "OTHER"


def settle(root):
    from ttbt_settle_display import refresh
    return refresh(root)


def report(exc):
    # Never pass exception text, URLs, response data or identifiers to fd 3.
    try:
        os.write(3, f"tt_settle_error={failure_code(exc)}\n".encode("ascii"))
    except OSError:
        pass


def main():
    try:
        late = settle(Path("state"))
    except Exception as exc:
        report(exc)
        raise
    if isinstance(late, Exception):
        # The state is complete and must be saved; the tt-overdue marker fails the run afterwards.
        report(late)


if __name__ == "__main__":
    main()
