"""Run docs/KIND_LIVE_SOCKET_DIAGNOSTIC_PROTOCOL.md on a fresh kind cluster.

Standard library only; needs docker, kind, kubectl and helm, and the nine images tagged
diag-20261224 (see the protocol). Run from the repository root:

    python3 scripts/kind_live_socket_diag.py

Writes evidence/kind_live_socket_diag_<date>.json and deletes the cluster at the end.
Exit status: 0 completed (whatever the rules found), 2 invalid.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "docs" / "KIND_LIVE_SOCKET_DIAGNOSTIC_PROTOCOL.md"
CLUSTER = "miniplay-diag"
CONTEXT = f"kind-{CLUSTER}"
TAG = "diag-20261224"
SERVICES = ["gateway", "session-svc", "score-svc", "leaderboard-svc", "admin-svc",
            "outbox-publisher", "stats-worker", "migrate", "load-probe"]
DEP_IMAGES = ["postgres:16", "redis:7.4-alpine", "apache/kafka:3.9.1"]
METRICS_SERVER = ("https://github.com/kubernetes-sigs/metrics-server/releases/download/"
                  "v0.7.2/components.yaml")
GATEWAY = "http://miniplay-gateway.miniplay.svc.cluster.local:8080"
# The chart's limits when this ran on 24 December. The gateway default has since been
# raised to 512Mi, so reproducing the failure needs --set gateway.resources.limits.memory=128Mi.
CHART_MEMORY_LIMITS = {"gateway": "128Mi", "session-svc": "128Mi", "score-svc": "192Mi",
                       "leaderboard-svc": "192Mi", "admin-svc": "96Mi",
                       "outbox-publisher": "96Mi", "stats-worker": "96Mi"}
VALUES_KEY = {"gateway": "gateway", "session-svc": "session", "score-svc": "score",
              "leaderboard-svc": "leaderboard", "admin-svc": "admin",
              "outbox-publisher": "outboxPublisher", "stats-worker": "statsWorker"}


# --- pure rules, unit-tested in scripts/test_kind_live_socket_diag.py -------------------------

def detail_status(detail: str) -> int | None:
    """HTTP status in a probe detail ('websocket HTTP 503: ...'); None if not that format."""
    match = re.match(r"websocket HTTP (\d+):", detail)
    return int(match.group(1)) if match else None


def classify(details: dict[str, int]) -> dict[str, int]:
    out = {"connection_level": 0, "http_status": 0, "unclassified": 0}
    for detail, count in details.items():
        status = detail_status(detail)
        if status is None:
            out["unclassified"] += count
        elif status == 0:
            out["connection_level"] += count
        else:
            out["http_status"] += count
    return out


def oom_in_window(after: dict, start: str, end: str) -> list[str]:
    """Deployments with a pod whose last termination was OOMKilled inside [start, end]."""
    killed = set()
    for pod in after.values():
        last = pod.get("last_terminated") or {}
        finished = last.get("finishedAt") or ""
        if last.get("reason") == "OOMKilled" and start <= finished <= end:
            killed.add(pod["deployment"])
    return sorted(killed)


def apply_rules(live: dict, runs_started: int, oom: list[str]) -> dict:
    errors = live.get("errors", 0)
    share = errors / runs_started if runs_started else 0.0
    kinds = classify(live.get("errorDetails") or {})
    if share < 0.01:
        rule = "R1"
    elif oom and kinds["connection_level"] > errors / 2:
        rule = "R2"
    elif kinds["http_status"] > errors / 2:
        rule = "R3"
    else:
        rule = "R4"
    return {"rule": rule, "live_connect_errors": errors, "runs_started": runs_started,
            "error_share": round(share, 4), "detail_kinds": kinds, "oom_killed": oom}


def report_from_log(text: str) -> dict | None:
    """The probe's final indented JSON report: from the last line that is exactly '{'."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line == "{"]
    if not starts:
        return None
    try:
        return json.loads("\n".join(lines[starts[-1]:]))
    except json.JSONDecodeError:
        return None


# --- side effects -------------------------------------------------------------------------------

def run(args: list[str], check: bool = True, timeout: int = 600, stdin: str | None = None) -> str:
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                            input=stdin)
    if check and result.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:6])} exited {result.returncode}: "
                           f"{(result.stderr or result.stdout)[-1500:]}")
    return result.stdout


def kubectl(*args: str, check: bool = True, timeout: int = 600, stdin: str | None = None) -> str:
    return run(["kubectl", "--context", CONTEXT, *args], check=check, timeout=timeout,
               stdin=stdin)


def free_gib() -> float:
    return round(shutil.disk_usage("/").free / 2**30, 2)


def now_utc() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pod_state() -> dict:
    raw = json.loads(kubectl("get", "pods", "-n", "miniplay", "-o", "json"))
    out = {}
    for pod in raw["items"]:
        name = pod["metadata"]["name"]
        deployment = pod["metadata"].get("labels", {}).get("app.kubernetes.io/name") or \
            next((s for s in CHART_MEMORY_LIMITS if name.startswith(f"miniplay-{s}-")), name)
        statuses = pod.get("status", {}).get("containerStatuses") or [{}]
        status = statuses[0]
        out[name] = {"deployment": deployment, "phase": pod["status"].get("phase"),
                     "restart_count": status.get("restartCount", 0),
                     "last_terminated": (status.get("lastState") or {}).get("terminated"),
                     "memory_limit": (pod["spec"]["containers"][0].get("resources", {})
                                      .get("limits", {}).get("memory"))}
    return out


def hpa() -> dict:
    raw = kubectl("get", "hpa", "-n", "miniplay", "-o", "json", check=False)
    try:
        items = json.loads(raw)["items"]
    except (json.JSONDecodeError, KeyError):
        return {}
    return {item["metadata"]["name"]: item.get("status", {}) for item in items}


def sample_top(samples: list, stop: threading.Event) -> None:
    while not stop.is_set():
        text = kubectl("top", "pod", "-n", "miniplay", "--no-headers", check=False, timeout=30)
        samples.append({"at": now_utc(), "top": [line.split() for line in text.splitlines()]})
        stop.wait(10)


def rung(label: str, total_rate: int, duration_s: int = 150) -> dict:
    per_pod = total_rate / 2
    pods = [f"probe-{label}-{side}" for side in ("a", "b")]
    before = pod_state()
    start = now_utc()
    for pod in pods:
        kubectl("run", pod, "-n", "miniplay", "--restart=Never",
                f"--image=miniplay/load-probe:{TAG}", "--image-pull-policy=Never", "--",
                "-gateway", GATEWAY, "-rate", f"{per_pod:g}", "-duration", f"{duration_s}s",
                "-prefix", pod.replace("-", "")[:12])
    samples: list = []
    stop = threading.Event()
    sampler = threading.Thread(target=sample_top, args=(samples, stop), daemon=True)
    sampler.start()
    deadline = time.monotonic() + duration_s + 420
    phases = {}
    while time.monotonic() < deadline:
        phases = {p: kubectl("get", "pod", p, "-n", "miniplay", "-o",
                             "jsonpath={.status.phase}", check=False).strip() for p in pods}
        if all(v in ("Succeeded", "Failed") for v in phases.values()):
            break
        time.sleep(10)
    stop.set()
    sampler.join(timeout=40)
    end = now_utc()
    after = pod_state()
    reports = {p: report_from_log(kubectl("logs", p, "-n", "miniplay", check=False))
               for p in pods}
    live = {"errors": 0, "errorDetails": {}}
    runs_started = 0
    for report in reports.values():
        if not report:
            continue
        runs_started += report.get("scheduledRuns", 0)
        item = report.get("results", {}).get("live_connect", {})
        live["errors"] += item.get("errors", 0)
        for detail, count in (item.get("errorDetails") or {}).items():
            live["errorDetails"][detail] = live["errorDetails"].get(detail, 0) + count
    events = kubectl("get", "events", "-n", "miniplay", "--sort-by=.lastTimestamp", "-o",
                     "custom-columns=TIME:.lastTimestamp,TYPE:.type,REASON:.reason,"
                     "OBJECT:.involvedObject.name,MESSAGE:.message", check=False)
    for pod in pods:
        kubectl("delete", "pod", pod, "-n", "miniplay", "--wait=false", check=False)
    oom = oom_in_window(after, start, end)
    return {"label": label, "total_rate": total_rate, "per_pod_rate": per_pod,
            "duration_s": duration_s, "start": start, "end": end, "probe_phases": phases,
            "probe_reports": reports, "live_connect_combined": live,
            "pods_before": before, "pods_after": after, "top_samples": samples,
            "events": events.splitlines()[-80:], "hpa_after": hpa(),
            "evaluation": apply_rules(live, runs_started, oom),
            "reports_missing": [p for p, r in reports.items() if not r]}


def helm_install(extra: list[str]) -> None:
    run(["helm", "--kube-context", CONTEXT, "upgrade", "--install", "miniplay",
         "deploy/helm/miniplay", "-n", "miniplay", "-f", "deploy/helm/miniplay/values-kind.yaml",
         "--set", f"image.tag={TAG}", *extra, "--wait", "--timeout", "6m"], timeout=480)


def setup(evidence: dict) -> None:
    missing = [s for s in SERVICES
               if not run(["docker", "images", "-q", f"miniplay/{s}:{TAG}"]).strip()]
    if missing:
        raise RuntimeError(f"images missing: {missing}")
    run(["kind", "delete", "cluster", "--name", CLUSTER], check=False)
    run(["kind", "create", "cluster", "--name", CLUSTER, "--wait", "180s"], timeout=600)
    # Only the MiniPlay images are loaded. The node pulls DEP_IMAGES itself: on 24 December
    # `kind load` could not import the multi-platform postgres:16 from Docker's image store.
    for image in [f"miniplay/{s}:{TAG}" for s in SERVICES]:
        run(["kind", "load", "docker-image", "--name", CLUSTER, image], timeout=600)
    kubectl("apply", "-f", METRICS_SERVER)
    kubectl("-n", "kube-system", "patch", "deployment", "metrics-server", "--type=json", "-p",
            '[{"op":"add","path":"/spec/template/spec/containers/0/args/-",'
            '"value":"--kubelet-insecure-tls"}]')
    kubectl("apply", "-f", "deploy/kind/deps.yaml")
    for name in ("postgres", "redis", "kafka"):
        kubectl("-n", "miniplay-deps", "rollout", "status", f"deployment/{name}", "--timeout=300s")
    time.sleep(10)
    for topic in ("score.events", "score.deadletter"):
        kubectl("-n", "miniplay-deps", "exec", "deploy/kafka", "--",
                "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:9092",
                "--create", "--if-not-exists", "--topic", topic, "--partitions", "3",
                "--replication-factor", "1", timeout=120)
    kubectl("create", "namespace", "miniplay")
    kubectl("-n", "miniplay", "create", "secret", "generic", "miniplay-local",
            "--from-literal=DATABASE_URL=postgres://miniplay:local-kind-only@postgres."
            "miniplay-deps.svc.cluster.local:5432/miniplay?sslmode=disable",
            "--from-literal=REDIS_URL=redis://redis.miniplay-deps.svc.cluster.local:6379/0",
            f"--from-literal=MINIPLAY_HMAC_SECRET={secrets.token_hex(24)}",
            f"--from-literal=MINIPLAY_ADMIN_TOKEN={secrets.token_hex(24)}")
    helm_install([])
    kubectl("-n", "kube-system", "rollout", "status", "deployment/metrics-server",
            "--timeout=300s")
    active = False
    for _ in range(40):
        status = hpa()
        conditions = [c for s in status.values() for c in s.get("conditions", [])]
        if any(c.get("type") == "ScalingActive" and c.get("status") == "True"
               for c in conditions):
            active = True
            break
        time.sleep(6)
    evidence["setup"] = {
        "hpa_scaling_active_before_rung": active, "hpa_before": hpa(),
        "metrics_server_manifest": METRICS_SERVER,
        "versions": {"kind": run(["kind", "version"]).strip(),
                     "kubectl": run(["kubectl", "version", "--client", "-o", "json"]).strip(),
                     "helm": run(["helm", "version", "--short"]).strip(),
                     "node": kubectl("get", "nodes", "-o",
                                     "jsonpath={.items[0].status.nodeInfo.kubeletVersion}")},
        "images": {s: run(["docker", "images", "-q", f"miniplay/{s}:{TAG}"]).strip()
                   for s in SERVICES}}


def main() -> int:
    today = dt.date.today().isoformat()
    output = ROOT / "evidence" / f"kind_live_socket_diag_{today}.json"
    evidence: dict = {
        "protocol": str(PROTOCOL.relative_to(ROOT)),
        "protocol_sha256": hashlib.sha256(PROTOCOL.read_bytes()).hexdigest(),
        "project_commit": run(["git", "rev-parse", "HEAD"]).strip(),
        "tree_clean_except_untracked": run(["git", "status", "--short", "-uno"]).strip() == "",
        "started_at": now_utc(), "free_disk_gib_start": free_gib(), "phases": {},
        "scope": "Unscored diagnostic on one laptop, one kind node, load generator on the "
                 "same machine, synthetic users. Not a capacity or production result."}

    def finish(code: int) -> int:
        run(["kind", "delete", "cluster", "--name", CLUSTER], check=False)
        evidence["cluster_deleted"] = CLUSTER not in run(["kind", "get", "clusters"],
                                                         check=False)
        evidence["free_disk_gib_end"] = free_gib()
        evidence["finished_at"] = now_utc()
        output.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps({"phases": {k: v.get("evaluation") for k, v in
                                     evidence["phases"].items()},
                          "invalid": evidence.get("invalid_reason"),
                          "scale_event": evidence.get("scale_event"),
                          "evidence": str(output)}, indent=1))
        return code

    if evidence["free_disk_gib_start"] < 20:
        evidence["invalid_reason"] = "free disk below 20 GiB"
        return finish(2)
    try:
        setup(evidence)
    except Exception as exc:  # noqa: BLE001 - any set-up failure makes the attempt invalid
        evidence["invalid_reason"] = f"setup: {exc}"[:3000]
        return finish(2)

    first = rung("p1", 60)
    evidence["phases"]["phase1"] = first
    last = first
    if first["evaluation"]["rule"] == "R2":
        extra = []
        for deployment in first["evaluation"]["oom_killed"]:
            if deployment in CHART_MEMORY_LIMITS:
                mib = int(CHART_MEMORY_LIMITS[deployment].removesuffix("Mi")) * 4
                extra += ["--set", f"{VALUES_KEY[deployment]}.resources.limits.memory={mib}Mi"]
        evidence["phase2_overrides"] = extra
        helm_install(extra)
        time.sleep(30)
        last = rung("p2", 60)
        evidence["phases"]["phase2"] = last
    if last["evaluation"]["error_share"] < 0.01:
        evidence["scale_event"] = False
        for total in (60, 90, 120):
            step = rung(f"p3r{total}", total)
            evidence["phases"][f"phase3_{total}"] = step
            replicas = kubectl("-n", "miniplay", "get", "deployment", "miniplay-score-svc", "-o",
                               "jsonpath={.status.replicas}", check=False).strip()
            desired = max((s.get("desiredReplicas", 1) for s in step["hpa_after"].values()),
                          default=1)
            rescale = any("SuccessfulRescale" in line for line in step["events"])
            step["scale_check"] = {"score_svc_replicas": replicas, "hpa_desired": desired,
                                   "successful_rescale_event": rescale}
            if desired > 1:
                evidence["scale_event"] = (replicas.isdigit() and int(replicas) > 1
                                           and rescale)
                break
            if step["evaluation"]["error_share"] > 0.05:
                break
    return finish(0)


if __name__ == "__main__":
    sys.exit(main())
