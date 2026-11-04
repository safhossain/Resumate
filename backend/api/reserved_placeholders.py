"""Reserved placeholder keys — enforced as sensitive and injected at render time.

Keys in ``RESERVED_SENSITIVE_KEYS`` must always be ``sensitive`` (never sent to
the LLM). If the user names a placeholder with one of these keys as ``tailor``,
the API auto-converts it to ``sensitive``.

Currently supported:
- ``date_0`` — today's date in the user's local calendar, formatted
  ``July 7, 2026`` (month name, day without leading zero, comma, year).
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

# Keys that must remain sensitive and receive pipeline injection.
# KNOB reserved.keys: keys forced to sensitive and filled locally at render time
RESERVED_SENSITIVE_KEYS: frozenset[str] = frozenset({"date_0"})

RESERVED_TRANSFORM_NOTES: dict[str, str] = {
    "date_0": (
        "date_0 is a reserved key — set to sensitive automatically. "
        "Today's date is injected when you generate output."
    ),
}


def is_reserved_key(key: str) -> bool:
    return key in RESERVED_SENSITIVE_KEYS


def resolve_reserved_type(key: str, requested_type: str) -> tuple[str, str | None]:
    """Return ``(final_type, reserved_note)`` for a placeholder key + requested type."""
    if key not in RESERVED_SENSITIVE_KEYS:
        return requested_type, None
    if requested_type == "sensitive":
        return "sensitive", None
    return "sensitive", RESERVED_TRANSFORM_NOTES.get(
        key,
        f"{key} is a reserved key — set to sensitive automatically.",
    )


def _now_in_zone(timezone_name: str | None) -> datetime:
    """Aware *now* in *timezone_name*, with fallbacks when tzdata is unavailable."""
    if timezone_name:
        try:
            return datetime.now(ZoneInfo(timezone_name))
        except Exception:
            pass
    try:
        return datetime.now(ZoneInfo("UTC"))
    except Exception:
        pass
    # Windows without tzdata: system local clock (same machine as the browser in dev).
    return datetime.now().astimezone()


# KNOB reserved.date_format: how date_0 is written (e.g. 'July 7, 2026')
def format_letter_date(timezone_name: str | None) -> str:
    """Format today's date as ``July 7, 2026`` in *timezone_name* (IANA)."""
    now = _now_in_zone(timezone_name)
    return f"{now.strftime('%B')} {now.day}, {now.year}"


def inject_reserved_sensitive_values(
    sensitive: dict[str, str],
    *,
    timezone: str | None = None,
) -> None:
    """Overwrite reserved keys in *sensitive* with computed values (in place)."""
    # KNOB-MIRROR reserved.keys: per-key injection logic
    if "date_0" in sensitive:
        sensitive["date_0"] = format_letter_date(timezone)
