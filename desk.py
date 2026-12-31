"""One local desk, one operator, one replayable batch of events."""
import argparse
import csv
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import sqlite3

ROOT = Path(__file__).resolve().parent
KINDS = {"offline", "online", "lockout", "bad_password"}
TRANSITIONS = {"New": "Investigating", "Investigating": "Resolved", "Resolved": "Investigating"}


def read_batch(stream):
    events = {}
    reader = csv.DictReader(stream)
    if reader.fieldnames != ["id", "time", "station", "kind", "detail"]:
        raise ValueError("Unexpected CSV header")
    for row in reader:
        if None in row or not all(row.values()):
            raise ValueError(f"Incomplete row {reader.line_num}")
        key = row["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", key):
            raise ValueError("Invalid event ID")
        if not re.fullmatch(r"[A-Z0-9_-]{1,40}", row["station"]) or row["kind"] not in KINDS:
            raise ValueError(f"Unknown station format or event kind at {key}")
        when = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
        if when.tzinfo is None or when.microsecond:
            raise ValueError("Use whole seconds and include a UTC offset")
        row["time"] = int(when.timestamp())
        if key in events and events[key] != row:
            raise ValueError(f"Conflicting event ID {key}")
        events[key] = row
    if not events:
        raise ValueError("Empty event file")
    return sorted(events.values(), key=lambda e: (e["time"], e["id"]))


def incidents(events):
    stations = {}
    for event in events:
        stations.setdefault(event["station"], []).append(event)
    for station, rows in stations.items():
        current = None
        for row in rows:
            if row["kind"] == "offline":
                if current is None:
                    current = {"id": row["id"], "station": station, "start": row["time"],
                               "end": None, "checks": 0, "events": []}
                current["checks"] += 1
                current["events"].append(row)
            if row["kind"] == "online" and current:
                current["end"] = row["time"]
                current["events"].append(row)
                yield current
                current = None
        if current:
            yield current


def build_cases(events):
    cases = []
    for case in incidents(events):
        start = case["start"]
        evidence = [e for e in events if e["station"] == case["station"]
                    and start - 300 <= e["time"] <= start
                    and e["kind"] in {"lockout", "bad_password"}]
        lock = any(e["kind"] == "lockout" for e in evidence)
        end = case["end"]
        case["priority"] = "P3" if end is not None else "P1" if lock else "P2"
        case["reason"] = ("Service returned. Confirm recovery." if end is not None else
                          "Lockout within five minutes before loss of service." if lock else
                          "Service down without a matching lockout.")
        case["events"] = evidence + case["events"]
        cases.append(case)
    return sorted(cases, key=lambda c: (c["priority"], -c["start"], c["id"]))


class Desk:
    def __init__(self, db, events):
        self.db = db
        self.cases = {c["id"]: c for c in build_cases(events)}
        self.as_of = events[-1]["time"]
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS batch (id INTEGER PRIMARY KEY, data TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS journal (
                ticket TEXT, revision INTEGER, state TEXT, note TEXT,
                at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(ticket, revision))""")
            batch = json.dumps(events, sort_keys=True)
            db.execute("INSERT OR IGNORE INTO batch VALUES (1, ?)", (batch,))
            if db.execute("SELECT data FROM batch").fetchone()[0] != batch:
                raise ValueError("This database belongs to another replay. Choose a new --db path.")

    def snapshot(self):
        cases = {k: dict(c, state="New", history=[]) for k, c in self.cases.items()}
        for key, state, note, at in self.db.execute(
                "SELECT ticket,state,note,at FROM journal ORDER BY revision"):
            cases[key]["history"].append(dict(state=state, note=note, at=at))
            cases[key]["state"] = state
        return {"cases": list(cases.values()), "asOf": self.as_of}

    def update(self, key, revision, note):
        if not isinstance(key, str) or key not in self.cases or type(revision) is not int:
            raise ValueError("Invalid case or revision")
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
            raise ValueError("Enter a note of 1 to 500 characters")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last = self.db.execute(
                "SELECT revision,state FROM journal WHERE ticket=? ORDER BY revision DESC LIMIT 1",
                (key,)).fetchone() or (0, "New")
            if revision != last[0]:
                raise RuntimeError("Case changed in another tab. Refresh and review the new note.")
            self.db.execute("INSERT INTO journal(ticket,revision,state,note) VALUES (?,?,?,?)",
                            (key, revision + 1, TRANSITIONS[last[1]], note.strip()))


class Handler(BaseHTTPRequestHandler):
    def send_data(self, code, body):
        html = isinstance(body, bytes)
        data = body if html else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send_error(403)
        if self.path == "/":
            return self.send_data(200, (ROOT / "desk.html").read_bytes())
        if self.path == "/cases":
            return self.send_data(200, self.server.desk.snapshot())
        self.send_error(404)

    def do_POST(self):
        if (self.path != "/cases" or self.headers.get("Host") != self.server.host
                or self.headers.get("Origin") != "http://" + self.server.host
                or self.headers.get_content_type() != "application/json"):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise ValueError("Invalid request length")
            data = json.loads(self.rfile.read(size))
            self.server.desk.update(data["id"], data["revision"], data["note"])
        except (ValueError, KeyError, TypeError):
            return self.send_data(400, {"error": "Check the case ID, revision and note."})
        except RuntimeError as err:
            return self.send_data(409, {"error": str(err)})
        self.send_data(200, self.server.desk.snapshot())


def serve():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "events.csv")
    parser.add_argument("--db", default=str(ROOT / "shift.db"))
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with args.csv.open(encoding="utf-8-sig", newline="") as stream:
        events = read_batch(stream)
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.desk = Desk(sqlite3.connect(args.db), events)
        server.host = "127.0.0.1:" + str(server.server_port)
        print("Open http://" + server.host, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    serve()
