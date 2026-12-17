"""Run the tool API with python3 -m alcovia."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlsplit

from .contract import TOOLS, ToolError
from .service import Service


ROOT = Path(__file__).resolve().parent.parent
ERROR_STATUS = {"forbidden": 403, "not_found": 404, "invalid_request": 400, "needs_clarification": 422}
MAX_BODY = 64 * 1024


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def invalid_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, body):
        payload = json.dumps(body, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def send_tool_error(self, error):
        self.send_json(ERROR_STATUS[error.code], {
            "ok": False,
            "error": {"code": error.code, "message": str(error)},
        })

    def read_payload(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 < length <= MAX_BODY:
                raise ValueError
            return json.loads(
                self.rfile.read(length).decode("utf-8"),
                object_pairs_hook=unique_keys,
                parse_constant=invalid_constant,
            )
        except (ValueError, RecursionError):
            raise ToolError("invalid_request", "Provide a valid UTF-8 JSON body of at most 64 KiB.") from None

    def do_GET(self):
        if urlsplit(self.path).path == "/tools":
            self.send_json(200, {"tools": list(TOOLS.values())})
        else:
            self.send_tool_error(ToolError("not_found", "Unknown endpoint."))

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            if path == "/reset":
                self.server.service.reset()
                self.send_json(200, {"ok": True, "data": {}})
                return
            prefix, separator, name = path.rpartition("/")
            if not separator or prefix != "/tools" or name not in TOOLS:
                raise ToolError("not_found", "Unknown endpoint or tool.")
            data = self.server.service.call(name, self.read_payload())
            self.send_json(200, {"ok": True, "data": data})
        except ToolError as error:
            self.send_tool_error(error)
        except OSError:
            self.log_error("Unable to access the action log.")
            self.send_json(500, {
                "ok": False,
                "error": {"code": "invalid_request", "message": "The action log is temporarily unavailable."},
            })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    options = parser.parse_args()
    with ThreadingHTTPServer((options.host, options.port), Handler) as server:
        server.service = Service(ROOT / "data", ROOT / "actions_log.jsonl")
        print(f"Alcovia tools listening on http://{options.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
