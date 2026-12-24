"""Unit tests for the gateway memory follow-up's criteria.

    python3 -m unittest scripts/test_kind_gateway_memory_check.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import kind_gateway_memory_check as check  # noqa: E402


def step(restarts_after=0, oom=False, live_errors=0, score_errors=0, runs=9000):
    last = {"reason": "OOMKilled", "finishedAt": "2026-12-24T09:01:00Z"} if oom else None
    report = {"scheduledRuns": runs // 2, "results": {
        "live_connect": {"count": 0, "errors": live_errors // 2},
        "score": {"count": 4000, "errors": score_errors // 2}}}
    return {"start": "2026-12-24T09:00:00Z", "end": "2026-12-24T09:05:00Z",
            "pods_before": {"g": {"deployment": "gateway", "restart_count": 0}},
            "pods_after": {"g": {"deployment": "gateway", "restart_count": restarts_after,
                                 "last_terminated": last}},
            "probe_reports": {"a": report, "b": report},
            "top_samples": [{"top": [["miniplay-score-svc-x-y", "51m", "20Mi"]]},
                            {"top": [["miniplay-score-svc-x-y", "142m", "20Mi"],
                                     ["miniplay-gateway-x-y", "300m", "90Mi"]]}]}


class Criteria(unittest.TestCase):
    def test_supported(self):
        self.assertEqual(check.verdict(step())["verdict"], "supported")

    def test_restart_makes_it_inconclusive(self):
        self.assertEqual(check.verdict(step(restarts_after=1))["verdict"], "inconclusive")

    def test_oom_in_window_makes_it_inconclusive(self):
        self.assertEqual(check.verdict(step(oom=True))["verdict"], "inconclusive")

    def test_live_errors_at_one_percent_not_supported(self):
        self.assertEqual(check.verdict(step(live_errors=90))["verdict"], "not supported")

    def test_score_errors_not_supported(self):
        self.assertEqual(check.verdict(step(score_errors=100))["verdict"], "not supported")

    def test_missing_reports_cannot_pass(self):
        s = step()
        s["probe_reports"] = {"a": None, "b": None}
        self.assertEqual(check.verdict(s)["verdict"], "not supported")

    def test_peak_millicores(self):
        self.assertEqual(check.peak_millicores(step()), 142)


if __name__ == "__main__":
    unittest.main()
