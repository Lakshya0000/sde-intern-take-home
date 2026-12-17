"""Scheduling checks and the durable action journal."""

from datetime import timedelta
import json
import os
import re

from .contract import ToolError


# Current scheduling FAQ F017, and winter break FAQ F016.
NOTICE = timedelta(hours=12)
MONTHLY_LIMIT = 3
DATETIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?P<offset>Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?"
)


class ActionLog:
    def __init__(self, path):
        self.path = path

    def read(self):
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream]

    def append(self, event):
        entry = (json.dumps(event, ensure_ascii=True) + "\n").encode("utf-8")
        with self.path.open("ab", buffering=0) as stream:
            size = stream.tell()
            try:
                if stream.write(entry) != len(entry):
                    raise OSError("Incomplete action log write")
                os.fsync(stream.fileno())
            except OSError:
                stream.truncate(size)
                raise

    def clear(self):
        with self.path.open("wb"):
            pass


def new_start(value, instant):
    match = DATETIME.fullmatch(value)
    try:
        if not match:
            raise ValueError
        start = instant(value)
    except ValueError:
        raise ToolError("invalid_request", "Provide a valid ISO 8601 date and time.") from None
    if not match["offset"] or match["offset"] == "-00:00":
        raise ToolError("needs_clarification", "Provide the UTC offset for the requested time.")
    return start


def overlaps(start, end, other, instant):
    other_start = instant(other["start"])
    other_end = other_start + timedelta(minutes=other["duration_min"])
    return start < other_end and other_start < end


def validate_reschedule(session, start, sessions, now, instant):
    original_start = instant(session["start"])
    if session["status"] != "scheduled" or original_start <= now:
        raise ToolError("invalid_request", "Only future scheduled sessions can be moved.")
    if original_start - now < NOTICE:
        raise ToolError("invalid_request", "Rescheduling requires at least 12 hours' notice.")
    if start <= now or start == original_start:
        raise ToolError("invalid_request", "Choose a different time in the future.")

    try:
        local_start = start.astimezone(now.tzinfo)
        end = start + timedelta(minutes=session["duration_min"])
        last_local_instant = (end - timedelta(microseconds=1)).astimezone(now.tzinfo)
        winter_break = any(
            (day.month == 12 and day.day >= 30) or (day.month == 1 and day.day <= 3)
            for day in (local_start, last_local_instant)
        )
    except (ValueError, OverflowError):
        raise ToolError("invalid_request", "Requested date and time is out of range.") from None
    if winter_break:
        raise ToolError("invalid_request", "Sessions cannot run during the 30 December to 3 January break.")

    for other in sessions:
        if other["session_id"] == session["session_id"] or other["status"] != "scheduled":
            continue
        shares_booking = (
            other["student_id"] == session["student_id"] or other["mentor_id"] == session["mentor_id"]
        )
        if shares_booking and overlaps(start, end, other, instant):
            raise ToolError("invalid_request", "That time overlaps an existing booking.")
