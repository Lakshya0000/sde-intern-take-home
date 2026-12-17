"""Authorization and query logic for the assistant tools."""

from dataclasses import dataclass
from datetime import date, datetime
import json
import re
from threading import Lock
from uuid import uuid4

from . import faqs
from .actions import ActionLog, MONTHLY_LIMIT, new_start, validate_reschedule
from .contract import TOOLS, ToolError, validate_call


def read_json(directory, name):
    return json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))


def instant(value):
    # Python 3.9 does not accept the ISO 8601 UTC suffix directly.
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def date_bound(value):
    if value is None:
        return None
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise ToolError("invalid_request", "Use YYYY-MM-DD for progress date bounds.") from None


def progress_date(value):
    if "/" in value:
        return datetime.strptime(value, "%d/%m/%Y").date()
    return date.fromisoformat(value)


def select(record, *fields):
    return {field: record[field] for field in fields}


def session_view(session):
    return {
        **select(session, "session_id", "student_id", "type", "mentor_name", "start", "duration_min", "status"),
        "summary": session["summary_for_family"] or None,
    }


def roadmap_view(roadmap):
    return {
        **select(roadmap, "student_id", "updated_at"),
        "goals": [
            {
                **select(goal, "goal_id", "title"),
                "milestones": [
                    select(item, "milestone_id", "title", "status", "due_date")
                    for item in goal["milestones"]
                ],
            }
            for goal in roadmap["goals"]
        ],
    }


@dataclass(frozen=True)
class Caller:
    caller_id: str
    role: str
    students: frozenset


class Service:
    def __init__(self, directory, log_path):
        self.lock = Lock()
        self.journal = ActionLog(log_path)
        meta = read_json(directory, "meta")
        self.now = instant(meta["now"])
        self.students = {row["student_id"]: row for row in read_json(directory, "students")}
        self.parents = {row["parent_id"]: row for row in read_json(directory, "parents")}
        self.coaches = {row["coach_id"]: row for row in read_json(directory, "coaches")}
        self.roadmaps = {row["student_id"]: row for row in read_json(directory, "roadmaps")}
        self.seed_sessions = {}
        for row in read_json(directory, "sessions"):
            session_id = row["session_id"]
            if session_id in self.seed_sessions and self.seed_sessions[session_id] != row:
                raise ValueError(f"Conflicting seed rows for session {session_id}")
            self.seed_sessions[session_id] = row
        self.progress = [
            {
                **select(row, "log_id", "text"),
                "student_id": row["student_id"].upper(),
                "date": progress_date(row["date"]).isoformat(),
            }
            for row in read_json(directory, "progress_logs")
        ]
        self.faqs = faqs.current_faqs(read_json(directory, "faqs"), self.now.date().isoformat())
        self.sessions = self.seed_sessions.copy()
        self.moves = {}
        for event in self.journal.read():
            self.apply(event)

    def reset(self):
        with self.lock:
            self.journal.clear()
            self.sessions = self.seed_sessions.copy()
            self.moves.clear()

    def apply(self, event):
        if event["tool"] == "reschedule_session":
            session_id = event["session_id"]
            self.sessions[session_id] = {**self.sessions[session_id], "start": event["new_datetime"]}
            month = instant(event["timestamp"]).astimezone(self.now.tzinfo).date().replace(day=1)
            key = event["student_id"], month
            self.moves[key] = self.moves.get(key, 0) + 1

    def record(self, caller, tool, fields):
        event = {
            "tool": tool,
            "timestamp": self.now.isoformat(),
            "caller_id": caller.caller_id,
            "role": caller.role,
            **fields,
        }
        self.journal.append(event)
        self.apply(event)

    def allowed_students(self, caller_id, role):
        directory = {"teen": self.students, "parent": self.parents, "coach": self.coaches}[role]
        caller = directory.get(caller_id)
        if caller is None:
            raise ToolError("forbidden", "This caller is not recognized for the supplied role.")
        if role == "teen":
            return {caller_id}
        assigned = {student_id for student_id in caller["student_ids"] if student_id in self.students}
        if role == "parent":
            return {student_id for student_id in assigned if caller_id in self.students[student_id]["parent_ids"]}
        return {student_id for student_id in assigned if caller_id == self.students[student_id]["coach_id"]}

    def require_student(self, allowed, student_id):
        if student_id not in self.students:
            raise ToolError("not_found", "No student has that ID.")
        if student_id not in allowed:
            raise ToolError("forbidden", "This caller cannot act for that student.")
        return self.students[student_id]

    def call(self, name, payload):
        if name not in TOOLS:
            raise ToolError("not_found", "Unknown tool.")
        caller_id, role, args = validate_call(name, payload)
        caller = Caller(caller_id, role, frozenset(self.allowed_students(caller_id, role)))
        if "student_id" in args:
            self.require_student(caller.students, args["student_id"])
        with self.lock:
            return getattr(self, name)(caller, args)

    def list_students(self, caller, args):
        def normalized(text):
            return " ".join(text.casefold().split())

        name = normalized(args.get("name", ""))
        students = []
        for student_id in sorted(caller.students):
            student = self.students[student_id]
            if name in normalized(student["name"]):
                students.append({
                    **select(student, "student_id", "grade", "coach_id", "status"),
                    "name": student["name"].strip(),
                })
        return {"students": students}

    def get_roadmap(self, caller, args):
        roadmap = self.roadmaps.get(args["student_id"])
        if roadmap is None:
            raise ToolError("not_found", "There is no roadmap on record for this student.")
        return roadmap_view(roadmap)

    def list_sessions(self, caller, args):
        status = args.get("status")
        sessions = []
        for row in self.sessions.values():
            if row["student_id"] != args["student_id"]:
                continue
            start = instant(row["start"])
            if status == "past" and start >= self.now:
                continue
            if status == "upcoming" and (start < self.now or row["status"] != "scheduled"):
                continue
            sessions.append((start, row["session_id"], row))
        sessions.sort(key=lambda item: item[:2])
        return {"sessions": [session_view(row) for _, _, row in sessions]}

    def get_progress(self, caller, args):
        lower, upper = date_bound(args.get("from")), date_bound(args.get("to"))
        if lower and upper and lower > upper:
            raise ToolError("invalid_request", "The from date must be on or before the to date.")
        entries = [
            row for row in self.progress
            if row["student_id"] == args["student_id"]
            and (lower is None or lower.isoformat() <= row["date"])
            and (upper is None or row["date"] <= upper.isoformat())
        ]
        return {"entries": sorted(entries, key=lambda row: (row["date"], row["log_id"]))}

    def search_faqs(self, caller, args):
        matches = faqs.search(self.faqs, caller.role, args["query"])
        if not matches:
            raise ToolError("not_found", "No visible FAQ answers that question.")
        return {"results": [select(row, "faq_id", "question", "answer", "updated_at") for row in matches]}

    def reschedule_session(self, caller, args):
        session_id = args["session_id"]
        session = self.sessions.get(session_id)
        if session is None:
            raise ToolError("not_found", "No session has that ID.")
        student_id = session["student_id"]
        student = self.require_student(caller.students, student_id)
        if student["status"] != "active":
            raise ToolError("invalid_request", "The student's programme must be active to move a session.")

        start = new_start(args["new_datetime"], instant)
        validate_reschedule(session, start, self.sessions.values(), self.now, instant)
        if self.moves.get((student_id, self.now.date().replace(day=1)), 0) >= MONTHLY_LIMIT:
            raise ToolError("invalid_request", "This student has used the three reschedules allowed this month.")
        self.record(caller, "reschedule_session", {
            "session_id": session_id,
            "student_id": student_id,
            "old_datetime": session["start"],
            "new_datetime": start.isoformat(),
        })
        return {"session": session_view(self.sessions[session_id])}

    def escalate_to_coach(self, caller, args):
        student_id = args["student_id"]
        coach_id = self.students[student_id]["coach_id"]
        if coach_id not in self.coaches or student_id not in self.coaches[coach_id]["student_ids"]:
            raise ToolError("not_found", "This student has no confirmed coach assignment.")
        task = {
            "task_id": f"T-{uuid4().hex}",
            "student_id": student_id,
            "coach_id": coach_id,
            "reason": args["reason"].strip(),
        }
        self.record(caller, "escalate_to_coach", {**task, "summary": args["summary"].strip()})
        return {"task": task}

    def log_feedback(self, caller, args):
        feedback = {"feedback_id": f"FB-{uuid4().hex}", "student_id": args["student_id"]}
        self.record(caller, "log_feedback", {**feedback, "text": args["text"]})
        return {"feedback": feedback}
