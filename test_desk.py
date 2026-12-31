from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from desk import Desk, build_cases, read_batch

SAMPLE = Path(__file__).with_name("events.csv").read_text(encoding="utf-8")
HEADER, *ROWS = SAMPLE.splitlines()


def events(*rows):
    return read_batch(StringIO("\n".join([HEADER, *rows])))


class Replay(unittest.TestCase):
    def test_out_of_order_and_duplicate(self):
        batch = events(*reversed(ROWS), ROWS[0])
        self.assertEqual(len(batch), 12)
        self.assertEqual(build_cases(batch), build_cases(events(*ROWS)))

    def test_conflicting_id(self):
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            events(ROWS[0], ROWS[0] + " revised")

    def test_bad_rows(self):
        for row in ("", "one,two", ROWS[0].replace("Z", ""), ROWS[0].replace("offline", "unknown")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                events(row)

    def test_timezones(self):
        self.assertEqual(events(ROWS[0]), events(ROWS[0].replace("05:42:00Z", "07:42:00+02:00")))

    def test_priority_and_repeat_checks(self):
        cases = build_cases(events(*ROWS))
        self.assertEqual([c["priority"] for c in cases], ["P1", "P2", "P2", "P3", "P3"])
        self.assertEqual(cases[0]["checks"], 2)
        self.assertEqual([e["id"] for e in cases[0]["events"]], ["103", "104", "105", "106", "107"])

    def test_recovery_separates_incidents(self):
        cases = build_cases(events(*ROWS[8:11]))
        self.assertEqual([c["id"] for c in cases], ["111", "109"])
        self.assertEqual(len(cases[1]["events"]), 2)

    def test_exact_five_minute_boundary(self):
        for time, priority in [("05:56:20", "P1"), ("05:56:19", "P2"), ("06:01:21", "P2")]:
            batch = events(ROWS[4].replace("06:01:00", time), ROWS[5])
            self.assertEqual(build_cases(batch)[0]["priority"], priority)

    def test_other_station_cannot_raise_priority(self):
        case = build_cases(events(ROWS[7], ROWS[8]))[0]
        self.assertEqual(case["priority"], "P2")

    def test_orphan_recovery_and_lockout(self):
        self.assertEqual(build_cases(events(ROWS[1], ROWS[4])), [])


class Journal(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.desk = Desk(self.db, events(*ROWS))

    def test_reopen_and_reload(self):
        for rev in range(3):
            self.desk.update("106", rev, "Review " + str(rev))
        case = Desk(self.db, events(*ROWS)).snapshot()["cases"][0]
        self.assertEqual([h["state"] for h in case["history"]],
                         ["Investigating", "Resolved", "Investigating"])

    def test_stale_writer(self):
        self.desk.update("106", 0, "First note")
        with self.assertRaises(RuntimeError):
            self.desk.update("106", 0, "Wrong revision")
        self.assertEqual(self.desk.snapshot()["cases"][0]["state"], "Investigating")

    def test_reject_bad_notes(self):
        for note in ["   ", "a" * 501, None]:
            with self.assertRaises(ValueError):
                self.desk.update("106", 0, note)

    def test_wrong_replay(self):
        with self.assertRaises(ValueError):
            Desk(self.db, events(ROWS[0]))


class LocalAPI(unittest.TestCase):
    def setUp(self):
        proc = subprocess.Popen([sys.executable, "desk.py", "--db", ":memory:", "--port", "0"],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        self.origin = proc.stdout.readline().strip().split()[-1]

    def post(self, origin):
        body = json.dumps({"id": "106", "revision": 0, "note": "Check spooler"}).encode()
        request = Request(self.origin + "/cases", body,
                          {"Origin": origin, "Content-Type": "application/json"})
        with urlopen(request, timeout=4) as response:
            return json.load(response)

    def test_update_and_conflict(self):
        self.assertEqual(self.post(self.origin)["cases"][0]["state"], "Investigating")
        with self.assertRaises(HTTPError) as err:
            self.post(self.origin)
        self.assertEqual(err.exception.code, 409)

    def test_origin_check(self):
        with self.assertRaises(HTTPError) as err:
            self.post("https://unrelated.example")
        self.assertEqual(err.exception.code, 403)

    def test_page_and_feed(self):
        with urlopen(self.origin, timeout=4) as response:
            self.assertIn(b"Incident desk", response.read())
        with urlopen(self.origin + "/cases", timeout=4) as response:
            self.assertEqual(len(json.load(response)["cases"]), 5)
