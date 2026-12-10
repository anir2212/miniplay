#!/usr/bin/env python3
"""Run the frozen React-portal check on disposable real local services."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time
import traceback
from datetime import datetime
from urllib.parse import quote
from urllib.request import urlopen
from zoneinfo import ZoneInfo

import full_stack_flag_check as prior


ROOT = prior.ROOT
PG_BIN = prior.PG_BIN
GO = prior.GO
PG_PORT = 55436
BASE = "http://127.0.0.1:18080"
REDIS = "miniplay-redis-portal-20261209"
KAFKA = "miniplay-kafka-portal-20261209"
PROTOCOL = ROOT / "docs/PORTAL_FULL_STACK_PROTOCOL.md"
DISK_FLOOR_KIB = 6 * 1024 * 1024


class InvalidRun(RuntimeError):
    """A dependency or setup condition prevents scoring."""


def command(args: list[str], *, env=None, cwd=ROOT, timeout=90) -> str:
    return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True,
                          capture_output=True, text=True).stdout


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def free_kib() -> int:
    return int(command(["df", "-k", str(ROOT)]).splitlines()[-1].split()[3])


def free_port(port: int) -> bool:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def preflight(evidence: Path) -> list[str]:
    problems = []
    for path in (GO, PG_BIN / "initdb", PG_BIN / "postgres", PROTOCOL,
                 ROOT / "web/node_modules/.bin/playwright",
                 Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")):
        if not path.is_file():
            problems.append(f"required file missing: {path}")
    if evidence.exists():
        problems.append(f"refusing existing evidence: {evidence}")
    for port in (PG_PORT, 16379, 19092, 18080, 18081, 18082, 18083, 18084):
        if not free_port(port):
            problems.append(f"port {port} is occupied")
    for name in (REDIS, KAFKA):
        result = subprocess.run(["docker", "container", "inspect", name],
                                capture_output=True)
        if result.returncode == 0:
            problems.append(f"container name already exists: {name}")
    for image in ("redis:7.4-alpine", "apache/kafka:3.9.1"):
        result = subprocess.run(["docker", "image", "inspect", image],
                                capture_output=True)
        if result.returncode != 0:
            problems.append(f"cached image missing: {image}")
    if free_kib() <= DISK_FLOOR_KIB:
        problems.append("free disk is at or below protocol's 6 GiB floor")
    return problems


def start_container(args: list[str], name: str) -> None:
    command(["docker", "run", "-d", "--rm", "--pull=never", "--name", name,
             *args], timeout=90)


def wait_kafka() -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["docker", "exec", KAFKA, "/opt/kafka/bin/kafka-topics.sh",
             "--bootstrap-server", "localhost:9092", "--list"],
            capture_output=True, timeout=20,
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    raise InvalidRun("Kafka did not become ready within 60 seconds")


def run(label: str) -> int:
    if not label.isidentifier():
        raise SystemExit("label must be a Python identifier")
    evidence = ROOT / "evidence" / f"portal_full_stack_{label}_2026-12-09.json"
    shots = ROOT / "evidence" / f"portal_full_stack_{label}_2026-12-09"
    report: dict = {
        "protocol": str(PROTOCOL.relative_to(ROOT)),
        "protocol_sha256": sha256(PROTOCOL),
        "commit_before_run": command(["git", "rev-parse", "HEAD"]).strip(),
        "date_sgt": datetime.now(ZoneInfo("Asia/Singapore")).date().isoformat(),
        "scope": "headless Chrome portal on disposable PostgreSQL, real Redis/Kafka and Go services; synthetic players",
        "containers": [REDIS, KAFKA], "checks": {}, "events": {}, "problems": [],
    }
    problems = preflight(evidence)
    if problems:
        report["status"] = "invalid"
        report["problems"] = problems
        evidence.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"status": "invalid", "problems": problems}))
        return 2

    work = ROOT / ".cache" / f"portal-full-stack-{os.getpid()}"
    work.parent.mkdir(exist_ok=True)
    work.mkdir()
    pg_data = work / "pg"
    processes: list[tuple[subprocess.Popen, object]] = []
    containers_started: list[str] = []
    pg_started = False
    env = os.environ.copy()
    env.update({
        "GOCACHE": str(ROOT / ".cache/go-build"),
        "GOMODCACHE": str(ROOT / ".cache/gomod"),
        "GOPATH": str(ROOT / ".cache/gopath"),
        "GOTOOLCHAIN": "local", "GOFLAGS": "-mod=readonly", "GOPROXY": "off",
        "DATABASE_URL": f"postgres://miniplay@127.0.0.1:{PG_PORT}/miniplay_portal_full?sslmode=disable",
        "REDIS_URL": "redis://127.0.0.1:16379/0",
        "KAFKA_BROKERS": "127.0.0.1:19092",
        "MINIPLAY_HMAC_SECRET": secrets.token_hex(24),
        "MINIPLAY_ADMIN_TOKEN": secrets.token_hex(24),
        "MINIPLAY_FLAG_TTL": "5s",
        "WEB_DIST": str(ROOT / "web/dist"),
        "MIGRATION_DIR": str(ROOT / "db/migrations"),
    })

    def sql(statement: str) -> str:
        return command([str(PG_BIN / "psql"), "-h", "127.0.0.1", "-p", str(PG_PORT),
                        "-U", "miniplay", "-d", "miniplay_portal_full", "-Atc", statement],
                       env=env).strip()

    def service(name: str, port: int) -> None:
        log = (work / f"{name}.log").open("w")
        local = env.copy()
        local["MINIPLAY_HTTP_ADDR"] = f"127.0.0.1:{port}"
        local.update({
            "SESSION_URL": "http://127.0.0.1:18081",
            "SCORE_URL": "http://127.0.0.1:18082",
            "LEADERBOARD_URL": "http://127.0.0.1:18083",
            "ADMIN_URL": "http://127.0.0.1:18084",
        })
        process = subprocess.Popen([str(work / name)], cwd=ROOT, env=local,
                                   stdout=log, stderr=subprocess.STDOUT)
        processes.append((process, log))
        if port:
            prior.wait_for_port(port)
        if process.poll() is not None:
            raise InvalidRun(f"{name} exited during startup")

    try:
        report["free_kib_before"] = free_kib()
        report["versions"] = {
            "postgres": command([str(PG_BIN / "postgres"), "--version"]).strip(),
            "go": command([str(GO), "version"], env=env).strip(),
            "redis": "redis:7.4-alpine", "kafka": "apache/kafka:3.9.1",
            "chrome": command(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                               "--version"]).strip(),
        }
        start_container(["-p", "127.0.0.1:16379:6379", "redis:7.4-alpine"], REDIS)
        containers_started.append(REDIS)
        start_container([
            "-p", "127.0.0.1:19092:19092",
            "-e", "KAFKA_NODE_ID=1",
            "-e", "KAFKA_PROCESS_ROLES=broker,controller",
            "-e", "KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093",
            "-e", "KAFKA_LISTENERS=INTERNAL://0.0.0.0:9092,EXTERNAL://0.0.0.0:19092,CONTROLLER://0.0.0.0:9093",
            "-e", "KAFKA_ADVERTISED_LISTENERS=INTERNAL://localhost:9092,EXTERNAL://127.0.0.1:19092",
            "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,EXTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT",
            "-e", "KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL",
            "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
            "-e", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1",
            "-e", "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1",
            "apache/kafka:3.9.1",
        ], KAFKA)
        containers_started.append(KAFKA)
        prior.wait_for_port(16379)
        prior.wait_for_port(19092)
        wait_kafka()
        for topic in ("score.events", "score.deadletter"):
            command(["docker", "exec", KAFKA, "/opt/kafka/bin/kafka-topics.sh",
                     "--bootstrap-server", "localhost:9092", "--create", "--if-not-exists",
                     "--topic", topic, "--partitions", "3", "--replication-factor", "1"],
                    timeout=60)
        if command(["docker", "exec", REDIS, "redis-cli", "DBSIZE"]).strip() != "0":
            raise InvalidRun("disposable Redis database was not empty")

        bins = ("migrate", "gateway", "session-svc", "score-svc", "leaderboard-svc",
                "admin-svc", "outbox-publisher", "stats-worker", "portal-check-backend",
                "abuse-scan")
        for name in bins:
            command([str(GO), "build", "-o", str(work / name), "./cmd/" + name],
                    env=env, timeout=180)
        command(["npm", "run", "build"], cwd=ROOT / "web", env=env, timeout=180)
        command([str(PG_BIN / "initdb"), "-D", str(pg_data), "-U", "miniplay",
                 "--auth=trust", "-E", "UTF8", "--locale=C"], env=env)
        command([str(PG_BIN / "pg_ctl"), "-D", str(pg_data),
                 "-o", f"-p {PG_PORT} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''",
                 "-l", str(work / "pg.log"), "-w", "start"], env=env)
        pg_started = True
        command([str(PG_BIN / "createdb"), "-h", "127.0.0.1", "-p", str(PG_PORT),
                 "-U", "miniplay", "miniplay_portal_full"], env=env)
        report["events"]["migrations"] = command([str(work / "migrate")], env=env).strip()
        seed_env = env.copy()
        seed_env["MINIPLAY_PORTAL_CHECK"] = "1"
        report["events"]["direct_seed"] = command(
            [str(work / "portal-check-backend"), "-seed", "40"], env=seed_env,
            timeout=120).strip().splitlines()[-1:]
        report["events"]["abuse_scan"] = json.loads(command([str(work / "abuse-scan")],
                                                           env=env, timeout=120))
        flagged = int(sql("SELECT COUNT(*) FROM flagged_runs"))
        if flagged <= 0:
            raise InvalidRun("synthetic abuse seed did not produce a flagged run")
        before_stats = json.loads(sql("SELECT json_agg(row_to_json(s)) FROM "
                                      "(SELECT game,accepted,score_sum FROM daily_stats ORDER BY game) s"))
        report["checks"]["seed"] = {"direct_rows": int(sql("SELECT COUNT(*) FROM scores")),
                                     "flagged_rows": flagged, "stats": before_stats}
        if report["checks"]["seed"]["direct_rows"] != 80 or any(
                row["accepted"] != 40 for row in before_stats):
            raise InvalidRun("synthetic seed did not create exactly 80 direct rows")

        service("session-svc", 18081)
        service("score-svc", 18082)
        service("leaderboard-svc", 18083)
        service("admin-svc", 18084)
        service("outbox-publisher", 0)
        service("stats-worker", 0)
        service("gateway", 18080)
        with urlopen(BASE + "/api/health", timeout=5) as response:
            if response.status != 200:
                raise InvalidRun("gateway health was not 200")

        shots.mkdir()
        browser_result = work / "browser.json"
        browser_env = env.copy()
        browser_env.update({
            "MINIPLAY_GATEWAY_URL": BASE,
            "MINIPLAY_FLAG_TTL_SECONDS": "5",
            "MINIPLAY_E2E_RESULT": str(browser_result),
            "MINIPLAY_E2E_SHOTS": str(shots),
            "MINIPLAY_E2E_OUTPUT": str(work / "playwright"),
        })
        browser = subprocess.run(
            [str(ROOT / "web/node_modules/.bin/playwright"), "test",
             "--config", "playwright.admin.config.ts"], cwd=ROOT / "web",
            env=browser_env, capture_output=True, text=True, timeout=360,
        )
        report["checks"]["playwright"] = {
            "exit_code": browser.returncode,
            "passed_lines": [line.strip() for line in browser.stdout.splitlines()
                             if "passed" in line or "failed" in line][-6:],
            "result_saved": browser_result.is_file(),
        }
        if browser_result.is_file():
            report["checks"]["browser"] = json.loads(browser_result.read_text())
        if browser.returncode != 0:
            raise RuntimeError("Playwright portal suite failed; inspect saved result and logs")

        rows_query = ("SELECT COALESCE(json_agg(row_to_json(r)),'[]') FROM ("
                      "SELECT s.run_id,s.user_id,s.game,s.score,s.base_score,s.multiplier,"
                      "s.flag_version,(o.published_at IS NOT NULL) AS published,"
                      "(p.event_id IS NOT NULL) AS processed FROM scores s "
                      "LEFT JOIN event_outbox o ON o.event_id='accepted:'||s.run_id "
                      "LEFT JOIN processed_events p ON p.event_id=o.event_id "
                      "WHERE s.user_id LIKE 'browser-%' ORDER BY s.user_id) r")
        deadline = time.monotonic() + 60
        while True:
            browser_rows = json.loads(sql(rows_query))
            if len(browser_rows) >= 5 and all(r["published"] and r["processed"]
                                             for r in browser_rows):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        report["checks"]["browser_scores"] = browser_rows
        if len(browser_rows) != 5 or any(
                not r["published"] or not r["processed"] or
                r["score"] != r["base_score"] * r["multiplier"] for r in browser_rows):
            raise RuntimeError("browser scores, outbox or worker rows did not match")
        final_stats = json.loads(sql("SELECT json_agg(row_to_json(s)) FROM "
                                     "(SELECT game,accepted,score_sum FROM daily_stats ORDER BY game) s"))
        baseline = {row["game"]: row for row in before_stats}
        observed = {row["game"]: row for row in final_stats}
        report["checks"]["stats"] = final_stats
        for game in baseline:
            browser_for_game = [r for r in browser_rows if r["game"] == game]
            if observed[game]["accepted"] != baseline[game]["accepted"] + len(browser_for_game) or (
                    observed[game]["score_sum"] != baseline[game]["score_sum"] +
                    sum(r["score"] for r in browser_for_game)):
                raise RuntimeError("daily aggregate does not include browser scores exactly once")

        doubled = next((r for r in browser_rows if r["multiplier"] == 2), None)
        if doubled is None:
            raise RuntimeError("no doubled browser score was stored")
        redis_score = command(["docker", "exec", REDIS, "redis-cli", "ZSCORE",
                               "board:rhythm:all", doubled["user_id"]]).strip()
        with urlopen(BASE + "/api/leaderboards?game=rhythm&period=all&user=" +
                     quote(doubled["user_id"]), timeout=10) as response:
            board = json.load(response)
        audit_count = int(sql("SELECT COUNT(*) FROM admin_audit"))
        report["checks"]["board_and_audit"] = {
            "user": doubled["user_id"], "score": doubled["score"],
            "redis_score": redis_score, "rest_my_rank": board.get("myRank"),
            "admin_audit_rows": audit_count,
        }
        if redis_score != str(doubled["score"]) or board.get("myRank") is None or audit_count < 4:
            raise RuntimeError("Redis/REST board or admin audit did not show browser result")
        if free_kib() <= DISK_FLOOR_KIB:
            raise InvalidRun("free disk reached the protocol's 6 GiB floor")
        report["status"] = "passed"
    except Exception as error:
        report["status"] = "invalid" if isinstance(error, InvalidRun) else "failed"
        report["problems"].append(f"{type(error).__name__}: {error}")
        report["traceback"] = traceback.format_exc(limit=3)
        report["service_log_tails"] = {}
        for name in ("gateway", "score-svc", "outbox-publisher", "stats-worker"):
            path = work / f"{name}.log"
            if path.is_file():
                report["service_log_tails"][name] = path.read_text(errors="replace").splitlines()[-8:]
    finally:
        for process, log in reversed(processes):
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            log.close()
        if pg_started:
            subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(pg_data), "-m", "fast",
                            "-w", "stop"], capture_output=True, timeout=30)
        for name in reversed(containers_started):
            subprocess.run(["docker", "stop", name], capture_output=True, timeout=45)
        shutil.rmtree(work)
        report["free_kib_after"] = free_kib()
        report["disposable_postgres_removed"] = not pg_data.exists()
        report["own_containers_stopped"] = all(subprocess.run(
            ["docker", "container", "inspect", name], capture_output=True).returncode != 0
            for name in containers_started)
        report["screenshots"] = {p.name: sha256(p) for p in shots.glob("*.png")}
        evidence.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"status": report["status"], "problems": report["problems"],
                          "evidence": str(evidence)}))
    return {"passed": 0, "failed": 1, "invalid": 2}[report["status"]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="first")
    args = parser.parse_args()
    raise SystemExit(run(args.label))
