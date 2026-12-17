"""Model-facing tool definitions and request validation."""


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


TEXT = {"type": "string", "minLength": 1}
DATE = {**TEXT, "format": "date", "description": "Calendar date in YYYY-MM-DD."}
STUDENT_ID = {
    **TEXT,
    "description": "Exact student ID from list_students. Ask which student if more than one fits.",
}


def tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


TOOLS = {
    spec["name"]: spec
    for spec in [
        tool(
            "list_students",
            "Find students this caller can act for. Use it to resolve names to IDs. "
            "If several students match, ask the caller which one they mean.",
            {"name": {**TEXT, "description": "Case-insensitive partial name. Omit to list all accessible students."}},
        ),
        tool(
            "get_roadmap",
            "Read a student's goals, milestones, due dates and statuses. "
            "If the roadmap is missing, tell the caller it is unavailable.",
            {"student_id": STUDENT_ID},
            ("student_id",),
        ),
        tool(
            "list_sessions",
            "Find a student's sessions, earliest first, with family-facing summaries. "
            "Use upcoming for future bookings, past for elapsed starts, or omit status "
            "to include every recorded session, including cancellations.",
            {
                "student_id": STUDENT_ID,
                "status": {"type": "string", "enum": ["upcoming", "past"]},
            },
            ("student_id",),
        ),
        tool(
            "get_progress",
            "Read dated progress entries for a student, earliest first. Bounds are "
            "inclusive and an omitted bound leaves that side of the range open.",
            {"student_id": STUDENT_ID, "from": DATE, "to": DATE},
            ("student_id",),
        ),
        tool(
            "search_faqs",
            "Find current programme FAQs this caller can see. Pass a focused question. "
            "If no entry matches, say the FAQ does not answer the question.",
            {"query": TEXT},
            ("query",),
        ),
        tool(
            "reschedule_session",
            "Move a future scheduled session. Use the exact ID from list_sessions "
            "and confirm the new date, time and UTC offset with the caller before calling. "
            "Current policy requires 12 hours' notice and allows three moves per student per month. "
            "If refused, explain the reason and ask for another time where appropriate.",
            {
                "session_id": {**TEXT, "description": "Exact session ID from list_sessions."},
                "new_datetime": {**TEXT, "format": "date-time", "description": "New start with a UTC offset."},
            },
            ("session_id", "new_datetime"),
        ),
        tool(
            "escalate_to_coach",
            "Record a follow-up task for the student's assigned coach. Use when the caller "
            "wants coach intervention. The tool records a task without delivering a message.",
            {
                "student_id": STUDENT_ID,
                "reason": {**TEXT, "description": "Short label describing why the coach needs to follow up."},
                "summary": {**TEXT, "description": "Concise, factual summary of the issue and requested follow-up."},
            },
            ("student_id", "reason", "summary"),
        ),
        tool(
            "log_feedback",
            "Record the caller's feedback or complaint about the programme for this student. "
            "Use the caller's wording. The tool records feedback without delivering a message.",
            {"student_id": STUDENT_ID, "text": TEXT},
            ("student_id", "text"),
        ),
    ]
}


def validate_call(name, payload):
    if not isinstance(payload, dict) or set(payload) != {"caller_id", "role", "args"}:
        raise ToolError("invalid_request", "Provide caller_id, role and args in a JSON object.")
    caller_id, role, args = (payload[key] for key in ("caller_id", "role", "args"))
    if not isinstance(role, str) or role not in ("teen", "parent", "coach"):
        raise ToolError("invalid_request", "Role must be teen, parent or coach.")
    if not isinstance(caller_id, str) or not caller_id.strip() or not isinstance(args, dict):
        raise ToolError("invalid_request", "Provide a caller ID and an arguments object.")

    schema = TOOLS[name]["parameters"]
    if set(args) - schema["properties"].keys():
        raise ToolError("invalid_request", "Unexpected tool argument.")
    for key in schema["required"]:
        if key not in args:
            raise ToolError("invalid_request", f"Provide {key}.")
    for key, value in args.items():
        field = schema["properties"][key]
        if not isinstance(value, str) or not value.strip():
            raise ToolError("invalid_request", f"{key} must be a non-empty string.")
        if "enum" in field and value not in field["enum"]:
            raise ToolError("invalid_request", f"Invalid value for {key}.")
    return caller_id, role, args
