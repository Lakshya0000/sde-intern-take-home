# Alcovia assistant tools

Run from the repository root with Python 3.9 or later. The service uses the standard library.

```sh
python3 -m alcovia
```

The service listens on `http://127.0.0.1:8000`. Pass `--port 8080` to override the port.

```sh
curl http://127.0.0.1:8000/tools
curl http://127.0.0.1:8000/tools/list_students \
  -H 'Content-Type: application/json' \
  -d '{"caller_id":"P004","role":"parent","args":{"name":"Sethi"}}'
curl -X POST http://127.0.0.1:8000/reset
python3 -m unittest discover -s tests -v
```

## Data and decisions

- The caller identity comes from the authenticated app boundary described in the brief. The service checks role membership against the data and requires both sides of parent and coach assignments to agree. Use the reset endpoint in this local evaluation environment.
- Name search trims whitespace and folds case. It returns all accessible matches so the assistant can ask which student the caller means. Paused students remain visible. Response fields are allowlisted. Sessions expose family summaries only. The seed's internal notes include private information and text addressed to the assistant.
- All comparisons use the clock in `data/meta.json`. Sessions sort by instant across UTC and India offsets. Upcoming means scheduled with a start at or after that clock. Past uses the start time even when the source status was never updated. Session status remains the recorded value. Identical session rows collapse to one.
- Progress dates are inclusive and normalized to ISO from the source's day-first dates. The lowercase student reference is normalized too. A missing roadmap returns `not_found`. A progress window or session list with zero records returns an empty list.
- FAQ search ranks word matches with a few aliases. The newest visible version of a duplicate question supersedes the earlier answer. I treat internal operations FAQs as coach-only. A query with no supported match returns `not_found`.
- Rescheduling follows FAQ F017 and F016. The original booking must be scheduled and at least 12 hours away. The new slot needs an explicit offset, must be in the future and clear of the student’s and mentor’s bookings and the winter break. The quota counts three successful moves across all callers for a student in the programme-local month when the move is made.
- Each successful action writes one line to `actions_log.jsonl`. A single process serializes action checks, writes and reset. Restarting replays moves and their quota usage. Reset restores the seed sessions and empties the journal.
