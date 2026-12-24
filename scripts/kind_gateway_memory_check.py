"""Run docs/KIND_GATEWAY_MEMORY_PROTOCOL.md: the diagnostic rung with a 512 Mi gateway limit.

Reuses scripts/kind_live_socket_diag.py's set-up and rung unchanged, adding one Helm override.
Run from the repository root:

    python3 scripts/kind_gateway_memory_check.py

Exit status: 0 supported, 1 not supported or inconclusive, 2 invalid.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import kind_live_socket_diag as diag  # noqa: E402

ROOT = diag.ROOT
PROTOCOL = ROOT / "docs" / "KIND_GATEWAY_MEMORY_PROTOCOL.md"
EARLIER = ROOT / "evidence" / "kind_live_socket_diag_2026-12-24.json"
OVERRIDE = ["--set", "gateway.resources.limits.memory=512Mi"]


# --- pure criteria, unit-tested in scripts/test_kind_gateway_memory_check.py ------------------

def totals(step: dict, metric: str) -> tuple[int, int]:
    ok = errors = 0
    for report in step["probe_reports"].values():
        item = (report or {}).get("results", {}).get(metric, {})
        ok += item.get("count", 0)
        errors += item.get("errors", 0)
    return ok, errors


def runs_started(step: dict) -> int:
    return sum((r or {}).get("scheduledRuns", 0) for r in step["probe_reports"].values())


def gateway_survived(step: dict) -> tuple[bool, dict]:
    def restarts(pods: dict) -> int:
        return sum(p["restart_count"] for p in pods.values() if p["deployment"] == "gateway")
    before, after = restarts(step["pods_before"]), restarts(step["pods_after"])
    oom = "gateway" in diag.oom_in_window(step["pods_after"], step["start"], step["end"])
    return before == after and not oom, {"restarts_before": before, "restarts_after": after,
                                         "oom_killed_in_window": oom}


def verdict(step: dict) -> dict:
    g1, g1_detail = gateway_survived(step)
    started = runs_started(step)
    _, live_errors = totals(step, "live_connect")
    score_ok, score_errors = totals(step, "score")
    attempts = score_ok + score_errors
    g2 = started > 0 and live_errors / started < 0.01
    g3 = attempts > 0 and score_errors / attempts < 0.01
    name = "inconclusive" if not g1 else ("supported" if g2 and g3 else "not supported")
    return {"verdict": name,
            "G1": {"holds": g1, **g1_detail},
            "G2": {"holds": g2, "live_connect_errors": live_errors, "runs_started": started},
            "G3": {"holds": g3, "score_errors": score_errors, "score_attempts": attempts}}


def peak_millicores(step: dict, prefix: str = "miniplay-score-svc-") -> int:
    peak = 0
    for sample in step["top_samples"]:
        for row in sample["top"]:
            if row and row[0].startswith(prefix) and len(row) > 1 and row[1].endswith("m"):
                peak = max(peak, int(row[1][:-1]))
    return peak


# --- run --------------------------------------------------------------------------------------

def main() -> int:
    original = diag.helm_install
    diag.helm_install = lambda extra: original(OVERRIDE + list(extra))
    output = ROOT / "evidence" / f"kind_gateway_memory_{dt.date.today().isoformat()}.json"
    evidence: dict = {
        "protocol": str(PROTOCOL.relative_to(ROOT)),
        "protocol_sha256": hashlib.sha256(PROTOCOL.read_bytes()).hexdigest(),
        "earlier_evidence_sha256": hashlib.sha256(EARLIER.read_bytes()).hexdigest(),
        "project_commit": diag.run(["git", "rev-parse", "HEAD"]).strip(),
        "tree_clean_except_untracked":
            diag.run(["git", "status", "--short", "-uno"]).strip() == "",
        "helm_override": OVERRIDE, "started_at": diag.now_utc(),
        "free_disk_gib_start": diag.free_gib(), "phases": {},
        "scope": "One laptop, one kind node, load generator on the same machine, synthetic "
                 "users. Not a capacity or production result."}

    def finish(code: int) -> int:
        diag.run(["kind", "delete", "cluster", "--name", diag.CLUSTER], check=False)
        evidence["cluster_deleted"] = diag.CLUSTER not in diag.run(
            ["kind", "get", "clusters"], check=False)
        evidence["free_disk_gib_end"] = diag.free_gib()
        evidence["finished_at"] = diag.now_utc()
        output.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps({"result": evidence.get("result"), "invalid":
                          evidence.get("invalid_reason"), "scale_event":
                          evidence.get("scale_event"), "evidence": str(output)}, indent=1))
        return code

    if evidence["free_disk_gib_start"] < 20:
        evidence["invalid_reason"] = "free disk below 20 GiB"
        return finish(2)
    try:
        diag.setup(evidence)
    except Exception as exc:  # noqa: BLE001 - any set-up failure makes the attempt invalid
        evidence["invalid_reason"] = f"setup: {exc}"[:3000]
        return finish(2)
    limit = {n: p["memory_limit"] for n, p in diag.pod_state().items()
             if p["deployment"] == "gateway"}
    evidence["gateway_memory_limit_applied"] = limit

    step = diag.rung("g1", 60)
    evidence["phases"]["rung"] = step
    result = verdict(step)
    result["score_svc_peak_millicores"] = peak_millicores(step)
    evidence["result"] = result
    if result["verdict"] != "supported":
        return finish(1)

    evidence["scale_event"] = False
    for total in (60, 90, 120):
        ladder = diag.rung(f"g3r{total}", total)
        evidence["phases"][f"hpa_{total}"] = ladder
        replicas = diag.kubectl("-n", "miniplay", "get", "deployment", "miniplay-score-svc",
                                "-o", "jsonpath={.status.replicas}", check=False).strip()
        desired = max((s.get("desiredReplicas", 1) for s in ladder["hpa_after"].values()),
                      default=1)
        rescale = any("SuccessfulRescale" in line for line in ladder["events"])
        started = runs_started(ladder)
        _, live_errors = totals(ladder, "live_connect")
        ladder["scale_check"] = {"score_svc_replicas": replicas, "hpa_desired": desired,
                                 "successful_rescale_event": rescale,
                                 "score_svc_peak_millicores": peak_millicores(ladder),
                                 "live_connect_error_share":
                                     round(live_errors / started, 4) if started else None,
                                 "gateway": gateway_survived(ladder)[1]}
        if desired > 1:
            evidence["scale_event"] = replicas.isdigit() and int(replicas) > 1 and rescale
            break
        if started and live_errors / started > 0.05:
            break
    return finish(0)


if __name__ == "__main__":
    sys.exit(main())
