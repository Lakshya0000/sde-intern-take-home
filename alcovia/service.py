"""Authorization and query logic for the assistant tools."""

from datetime import date, datetime
import json
import re

from . import faqs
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


class Service:
    def __init__(self, directory):
        meta = read_json(directory, "meta")
        self.now = instant(meta["now"])
        self.timezone = self.now.tzinfo
        self.students = {row["student_id"]: row for row in read_json(directory, "students")}
        self.parents = {row["parent_id"]: row for row in read_json(directory, "parents")}
        self.coaches = {row["coach_id"]: row for row in read_json(directory, "coaches")}
        self.roadmaps = {row["student_id"]: row for row in read_json(directory, "roadmaps")}
        self.sessions = {}
        for row in read_json(directory, "sessions"):
            session_id = row["session_id"]
            if session_id in self.sessions and self.sessions[session_id] != row:
                raise ValueError(f"Conflicting seed rows for session {session_id}")
            self.sessions[session_id] = row
        self.progress = [
            {**select(row, "log_id", "text"), "student_id": row["student_id"].upper(),
             "date": progress_date(row["date"]).isoformat()}
            for row in read_json(directory, "progress_logs")
        ]
        self.faqs = faqs.current_faqs(read_json(directory, "faqs"), self.now.date().isoformat())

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
        allowed = self.allowed_students(caller_id, role)
        if "student_id" in args:
            self.require_student(allowed, args["student_id"])
        return getattr(self, name)(allowed, role, args)

    def list_students(self, allowed, role, args):
        def normalized(text):
            return " ".join(text.casefold().split())

        name = normalized(args.get("name", ""))
        students = []
        for student_id in sorted(allowed):
            student = self.students[student_id]
            if name in normalized(student["name"]):
                students.append({
                    **select(student, "student_id", "grade", "coach_id", "status"),
                    "name": student["name"].strip(),
                })
        return {"students": students}

    def get_roadmap(self, allowed, role, args):
        roadmap = self.roadmaps.get(args["student_id"])
        if roadmap is None:
            raise ToolError("not_found", "There is no roadmap on record for this student.")
        return roadmap_view(roadmap)

    def list_sessions(self, allowed, role, args):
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

    def get_progress(self, allowed, role, args):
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

    def search_faqs(self, allowed, role, args):
        matches = faqs.search(self.faqs, role, args["query"])
        if not matches:
            raise ToolError("not_found", "No visible FAQ answers that question.")
        return {"results": [select(row, "faq_id", "question", "answer", "updated_at") for row in matches]}
