"""Unit tests for the kind diagnostic's fixed rules.

    python3 -m unittest scripts/test_kind_live_socket_diag.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import kind_live_socket_diag as diag  # noqa: E402

REFUSED = "websocket HTTP 0: failed to WebSocket dial: dial tcp 10.96.0.1:8080: connect: refused"
UNAVAILABLE = "websocket HTTP 503: failed to WebSocket dial: expected handshake response status code 101 but got 503"


class Rules(unittest.TestCase):
    def test_status_parsing(self):
        self.assertEqual(diag.detail_status(REFUSED), 0)
        self.assertEqual(diag.detail_status(UNAVAILABLE), 503)
        self.assertIsNone(diag.detail_status("other errors (sample limit reached)"))

    def test_r1_below_one_percent(self):
        self.assertEqual(diag.apply_rules({"errors": 8, "errorDetails": {REFUSED: 8}}, 900, ["gateway"])["rule"], "R1")

    def test_r2_needs_oom_and_connection_level_majority(self):
        live = {"errors": 100, "errorDetails": {REFUSED: 60, UNAVAILABLE: 40}}
        self.assertEqual(diag.apply_rules(live, 900, ["gateway"])["rule"], "R2")
        self.assertEqual(diag.apply_rules(live, 900, [])["rule"], "R4")

    def test_r3_http_status_majority(self):
        live = {"errors": 100, "errorDetails": {REFUSED: 40, UNAVAILABLE: 60}}
        self.assertEqual(diag.apply_rules(live, 900, ["gateway"])["rule"], "R3")

    def test_unclassified_overflow_counts_against_both(self):
        live = {"errors": 100, "errorDetails": {REFUSED: 50, "other errors (sample limit reached)": 50}}
        self.assertEqual(diag.apply_rules(live, 900, ["gateway"])["rule"], "R4")

    def test_oom_window(self):
        after = {"g": {"deployment": "gateway", "last_terminated": {"reason": "OOMKilled", "finishedAt": "2026-12-24T08:05:00Z"}},
                 "s": {"deployment": "session-svc", "last_terminated": {"reason": "OOMKilled", "finishedAt": "2026-12-24T07:00:00Z"}},
                 "l": {"deployment": "leaderboard-svc", "last_terminated": {"reason": "Error", "finishedAt": "2026-12-24T08:05:00Z"}}}
        self.assertEqual(diag.oom_in_window(after, "2026-12-24T08:00:00Z", "2026-12-24T08:10:00Z"), ["gateway"])

    def test_report_from_log_takes_final_json(self):
        text = "2026/12/24 log line\n{\n  \"scheduledRuns\": 4500\n}\n"
        self.assertEqual(diag.report_from_log(text), {"scheduledRuns": 4500})
        self.assertIsNone(diag.report_from_log("no report"))


if __name__ == "__main__":
    unittest.main()
