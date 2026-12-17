from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from alcovia.__main__ import Handler
from alcovia.contract import ToolError
from alcovia.service import Service


DATA = Path(__file__).resolve().parents[1] / "data"


def request(caller_id, role, **args):
    return {"caller_id": caller_id, "role": role, "args": args}


class ToolTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = Path(directory.name) / "actions_log.jsonl"
        self.service = Service(DATA, self.log)

    def call(self, tool_name, caller_id, role, **args):
        return self.service.call(tool_name, request(caller_id, role, **args))

    def assert_error(self, code, tool_name, caller_id, role, **args):
        with self.assertRaises(ToolError) as caught:
            self.call(tool_name, caller_id, role, **args)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def move(self, session_id, new_datetime, caller_id="P014", role="parent"):
        return self.call("reschedule_session", caller_id, role,
                         session_id=session_id, new_datetime=new_datetime)["session"]

    def test_all_sample_calls(self):
        samples = json.loads((DATA / "sample_calls.json").read_text(encoding="utf-8"))
        for sample in samples:
            with self.subTest(tool=sample["tool"]):
                actual = self.service.call(sample["tool"], sample["request"])
                expected = sample["response"]["data"]
                for section, id_key in (("task", "task_id"), ("feedback", "feedback_id")):
                    if section in expected:
                        self.assertTrue(actual[section][id_key])
                        expected[section][id_key] = actual[section][id_key]
                self.assertEqual(actual, expected)

    def test_identity_and_role_are_checked_for_every_tool(self):
        for name, args in (
            ("list_students", {}),
            ("get_roadmap", {"student_id": "ST005"}),
            ("list_sessions", {"student_id": "ST005"}),
            ("get_progress", {"student_id": "ST005"}),
            ("search_faqs", {"query": "refund policy"}),
            ("reschedule_session", {"session_id": "S002", "new_datetime": "2026-12-28T09:00+05:30"}),
            ("escalate_to_coach", {"student_id": "ST005", "reason": "schedule", "summary": "Needs help"}),
            ("log_feedback", {"student_id": "ST005", "text": "Please add another workshop."}),
        ):
            with self.subTest(tool=name):
                self.assert_error("forbidden", name, "P004", "coach", **args)
        self.assertFalse(self.log.exists())

    def test_parents_and_coaches_use_their_own_relationships(self):
        for parent in ("P006", "P007"):
            students = self.call("list_students", parent, "parent")["students"]
            self.assertEqual([row["student_id"] for row in students], ["ST008"])
        siblings = self.call("list_students", "P004", "parent", name=" SETHI ")["students"]
        self.assertEqual([row["student_id"] for row in siblings], ["ST005", "ST006"])
        self.assertEqual(set(siblings[0]), {"student_id", "name", "grade", "coach_id", "status"})
        matches = self.call("list_students", "C02", "coach", name=" AARAV ")["students"]
        self.assertEqual([row["student_id"] for row in matches], ["ST003", "ST011"])
        self.assertFalse(matches[1]["name"].startswith(" "))
        self.assert_error("forbidden", "get_roadmap", "ST005", "teen", student_id="ST006")
        self.assert_error("forbidden", "get_progress", "C01", "coach", student_id="ST006")
        self.assert_error("forbidden", "log_feedback", "P007", "parent", student_id="ST012", text="Feedback")
        self.assert_error("not_found", "get_roadmap", "ST015", "teen", student_id="ST015")
        self.assertEqual(self.call("get_progress", "ST015", "teen", student_id="ST015"), {"entries": []})

    def test_sessions_use_instants_and_hide_notes_for_all_roles(self):
        upcoming = self.call("list_sessions", "ST007", "teen", student_id="ST007", status="upcoming")
        self.assertEqual(upcoming["sessions"][0]["session_id"], "S007")
        past = self.call("list_sessions", "ST002", "teen", student_id="ST002", status="past")["sessions"]
        self.assertIn("S006", [row["session_id"] for row in past])
        for caller_id, role in (("P003", "parent"), ("ST003", "teen"), ("C02", "coach")):
            sessions = self.call("list_sessions", caller_id, role, student_id="ST003")["sessions"]
            row = next(row for row in sessions if row["session_id"] == "S010")
            self.assertEqual(set(row), {"session_id", "student_id", "type", "mentor_name",
                                        "start", "duration_min", "status", "summary"})
            self.assertEqual(row["summary"], "Presented app wireframes and got feedback.")
        zoya = self.call("list_sessions", "ST012", "teen", student_id="ST012")["sessions"]
        self.assertEqual([row["session_id"] for row in zoya].count("S057"), 1)
        meera = self.call("list_sessions", "ST004", "teen", student_id="ST004", status="upcoming")["sessions"]
        self.assertEqual([row["session_id"] for row in meera], ["S028"])

    def test_progress_normalizes_source_dates_and_ids(self):
        result = self.call("get_progress", "P002", "parent", student_id="ST002",
                           **{"from": "2026-12-17", "to": "2026-12-17"})
        self.assertEqual(result["entries"], [{
            "log_id": "L006",
            "student_id": "ST002",
            "date": "2026-12-17",
            "text": "Updated the project board and closed two tasks.",
        }])
        entries = self.call("get_progress", "ST003", "teen", student_id="ST003")["entries"]
        self.assertEqual(len(entries), 4)
        self.assertTrue(all(row["student_id"] == "ST003" for row in entries))
        self.assert_error("invalid_request", "get_progress", "ST003", "teen",
                          student_id="ST003", **{"from": "2026-12-21", "to": "2026-12-20"})
        self.assert_error("invalid_request", "get_progress", "ST003", "teen",
                          student_id="ST003", to="2026-02-30")

    def test_faqs_apply_recency_audience_and_minimum_relevance(self):
        for query, faq_id in (("money back", "F018"), ("move a session", "F017"),
                              ("mentor session duration", "F004")):
            with self.subTest(query=query):
                rows = self.call("search_faqs", "P001", "parent", query=query)["results"]
                self.assertEqual([row["faq_id"] for row in rows], [faq_id])
        for query in ("retention discount", "escalation SLA", "train ticket prices", "session password"):
            with self.subTest(query=query):
                self.assert_error("not_found", "search_faqs", "P001", "parent", query=query)
        rows = self.call("search_faqs", "C01", "coach", query="escalation SLA")["results"]
        self.assertEqual(rows[0]["faq_id"], "F021")

    def test_refused_moves_leave_no_log(self):
        cases = (
            ("forbidden", "P014", "S001", "2026-12-28T10:00:00+05:30"),
            ("not_found", "P014", "S999", "2026-12-28T10:00:00+05:30"),
            ("invalid_request", "P002", "S006", "2026-12-28T10:00:00+05:30"),
            ("invalid_request", "P005", "S009", "2026-12-28T10:00:00+05:30"),
            ("invalid_request", "P008", "S007", "2026-12-28T10:00:00+05:30"),
            ("invalid_request", "P014", "S005", "2026-12-20T15:00:00Z"),
            ("invalid_request", "P014", "S005", "2026-12-29T11:00:00Z"),
            ("invalid_request", "P014", "S005", "2026-12-29T18:15:00Z"),
            ("invalid_request", "P014", "S005", "2027-01-03T18:00:00+05:30"),
            ("invalid_request", "P014", "S005", "2026-02-30T16:30:00+05:30"),
            ("needs_clarification", "P014", "S005", "2026-12-28T16:30:00"),
        )
        for code, caller, session, time in cases:
            with self.subTest(session=session, time=time):
                self.assert_error(code, "reschedule_session", caller, "parent",
                                  session_id=session, new_datetime=time)
        self.assertFalse(self.log.exists())

    def test_conflicts_check_both_people_and_allow_adjacent_slots(self):
        # S004 shares its student with S036 and its mentor with S048.
        for session_id, proposed in (
            ("S036", "2026-12-24T17:25:00+05:30"),
            ("S004", "2026-12-24T16:30:00+05:30"),
        ):
            message = self.assert_error("invalid_request", "reschedule_session", "P004", "parent",
                                        session_id=session_id, new_datetime=proposed)
            self.assertEqual(message, "That time overlaps an existing booking.")
        self.assertEqual(self.move("S004", "2026-12-24T16:45:00+05:30", "P004")["session_id"], "S004")

    def test_shared_quota_persists_across_restart_and_reset_clears_it(self):
        self.move("S005", "2026-12-22T11:00:00+05:30")
        self.move("S005", "2026-12-24T11:00:00+05:30", "ST014", "teen")
        self.move("S005", "2027-01-06T11:00:00+05:30", "C02", "coach")
        self.service = Service(DATA, self.log)
        reschedules = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(reschedules), 3)
        self.assertEqual(json.loads(reschedules[0])["timestamp"], "2026-12-21T10:00:00+05:30")
        self.assert_error("invalid_request", "reschedule_session", "P014", "parent",
                          session_id="S005", new_datetime="2027-01-09T11:00:00+05:30")
        sessions = self.call("list_sessions", "P014", "parent", student_id="ST014", status="upcoming")
        self.assertEqual(sessions["sessions"][-1]["start"], "2027-01-06T11:00:00+05:30")
        self.service.reset()
        self.assertEqual(self.log.read_text(encoding="utf-8"), "")
        sessions = self.call("list_sessions", "P014", "parent", student_id="ST014", status="upcoming")
        self.assertEqual(sessions["sessions"][-1]["start"], "2026-12-29T16:30:00+05:30")
        self.move("S005", "2026-12-22T11:00:00+05:30")

    def test_failed_journal_write_leaves_session_unchanged(self):
        with patch.object(self.service.journal, "append", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.move("S005", "2026-12-28T09:00:00+05:30")
        sessions = self.call("list_sessions", "P014", "parent", student_id="ST014", status="upcoming")
        self.assertEqual(sessions["sessions"][-1]["start"], "2026-12-29T16:30:00+05:30")

    def test_concurrent_moves_cannot_double_book_mentor(self):
        def attempt(caller_id, session_id):
            try:
                self.move(session_id, "2026-12-23T14:00:00+05:30", caller_id)
                return "moved"
            except ToolError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(attempt, caller, session)
                       for caller, session in (("P001", "S001"), ("P004", "S002"))]
        outcomes = [result.result() for result in results]
        self.assertCountEqual(outcomes, ["moved", "That time overlaps an existing booking."])
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 1)

    def test_escalations_and_feedback_keep_payloads_in_the_log(self):
        task = self.call("escalate_to_coach", "P009", "parent", student_id="ST009",
                         reason="mentor_change", summary="Football practice at the old time.")["task"]
        feedback = self.call("log_feedback", "ST009", "teen", student_id="ST009",
                             text="The workshop worked well.\nPlease add another.")["feedback"]
        first, second = self.service.journal.read()
        self.assertEqual(first["task_id"], task["task_id"])
        self.assertEqual(task["coach_id"], "C02")
        self.assertEqual(first["summary"], "Football practice at the old time.")
        self.assertNotIn("summary", task)
        self.assertEqual(second["feedback_id"], feedback["feedback_id"])
        self.assertEqual(second["text"], "The workshop worked well.\nPlease add another.")


class HttpTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.service = Service(DATA, Path(directory.name) / "actions_log.jsonl")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.port = server.server_port

    def send(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.getheader("Content-Type"), "application/json")
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    @patch.object(Handler, "log_message")
    def test_discovery_tool_calls_and_reset(self, _log):
        status, result = self.send("GET", "/tools")
        self.assertEqual(status, 200)
        schemas = {tool["name"]: tool["parameters"] for tool in result["tools"]}
        self.assertEqual(len(schemas), 8)
        self.assertEqual(schemas["reschedule_session"]["required"], ["session_id", "new_datetime"])

        path = "/tools/reschedule_session"
        move = json.dumps(request("P014", "parent", session_id="S005", new_datetime="2026-12-28T11:30Z"))
        status, result = self.send("POST", path, move)
        self.assertEqual(status, 200)
        self.assertEqual(result["data"]["session"]["start"], "2026-12-28T11:30:00+00:00")
        self.assertEqual(self.send("POST", "/reset"), (200, {"ok": True, "data": {}}))

        status, result = self.send("POST", "/tools/list_sessions",
                                   json.dumps(request("P014", "parent", student_id="ST014", status="upcoming")))
        self.assertEqual(status, 200)
        self.assertEqual(result["data"]["sessions"][-1]["start"], "2026-12-29T16:30:00+05:30")

    @patch.object(Handler, "log_message")
    def test_invalid_requests_have_a_consistent_envelope(self, _log):
        for path, body, status, code in (
            ("/tools/list_students", b"{", 400, "invalid_request"),
            ("/tools/list_students", b"\xff", 400, "invalid_request"),
            ("/tools/list_students", '{"caller_id":"P001","role":"parent","args":{},"args":{}}',
             400, "invalid_request"),
            ("/tools/list_students", json.dumps(request("P001", "coach")), 403, "forbidden"),
            ("/tools/list_sessions", json.dumps(request("P001", "parent", student_id="ST001", status=[])),
             400, "invalid_request"),
            ("/tools/get_roadmap", json.dumps(request("P001", "parent")), 400, "invalid_request"),
            ("/tools/list_students", json.dumps(request("P001", "parent", student_id="ST002")),
             400, "invalid_request"),
            ("/tools/anything_else", "{}", 404, "not_found"),
        ):
            with self.subTest(path=path, body=body):
                actual_status, result = self.send("POST", path, body)
                self.assertEqual(actual_status, status)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], code)
                self.assertIsInstance(result["error"]["message"], str)


if __name__ == "__main__":
    unittest.main()
