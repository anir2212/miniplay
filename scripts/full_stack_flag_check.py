#!/usr/bin/env python3
"""Check the frozen full-stack flag protocol with disposable local services."""

import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent.parent
PG_BIN = Path("/opt/homebrew/opt/postgresql@18/bin")
LOCAL_GO = ROOT / ".toolchain/go/bin/go"
GO = LOCAL_GO if LOCAL_GO.is_file() else Path(shutil.which("go") or "/nonexistent/go")
EVIDENCE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence/full_stack_flag_2026-12-07.json"
PG_PORT = 55435
BASE = "http://127.0.0.1:18080"
REDIS_CONTAINER = "miniplay-redis-full-20261207"
KAFKA_CONTAINER = "miniplay-kafka-full-20261207"


def command(args, *, env=None, timeout=90, capture=True):
    return subprocess.run(
        args, cwd=ROOT, env=env, timeout=timeout, check=True,
        text=True, stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    ).stdout


def request(path, *, method="GET", body=None, token=None):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    req = Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


def wait_for_port(port, *, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"port {port} did not start")


def assert_equal(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def main():
    evidence = {
        "protocol": "docs/FULL_STACK_FLAG_PROTOCOL.md",
        "commit_before_run": command(["git", "rev-parse", "HEAD"]).strip(),
        "date": datetime.now(ZoneInfo("Asia/Singapore")).date().isoformat(),
        "scope": "one local Mac, synthetic demo users; fresh PostgreSQL, Redis and Kafka",
        "containers": [REDIS_CONTAINER, KAFKA_CONTAINER],
        "checks": {},
        "status": "started",
    }
    cache_root = ROOT / ".cache"
    cache_root.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="full-stack-flag.", dir=cache_root))
    processes = []
    pg_started = False
    pg_data = work / "pg"
    env = os.environ.copy()
    env.update({
        "GOCACHE": str(ROOT / ".cache/go-build"),
        "GOMODCACHE": str(ROOT / ".cache/gomod"),
        "GOPATH": str(ROOT / ".cache/gopath"),
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-mod=readonly",
        "GOPROXY": "off",
        "DATABASE_URL": f"postgres://miniplay@127.0.0.1:{PG_PORT}/miniplay_full_flag?sslmode=disable",
        "REDIS_URL": "redis://127.0.0.1:16379/0",
        "KAFKA_BROKERS": "127.0.0.1:19092",
        "MINIPLAY_HMAC_SECRET": secrets.token_hex(24),
        "MINIPLAY_ADMIN_TOKEN": secrets.token_hex(24),
        "MINIPLAY_FLAG_TTL": "5s",
        "WEB_DIST": str(ROOT / "web/dist"),
        "MIGRATION_DIR": str(ROOT / "db/migrations"),
    })

    def sql(statement):
        return command([str(PG_BIN / "psql"), "-h", "127.0.0.1", "-p", str(PG_PORT),
                        "-U", "miniplay", "-d", "miniplay_full_flag", "-Atc", statement], env=env).strip()

    def service(name, port):
        log = (work / f"{name}.log").open("w")
        local = env.copy()
        local["MINIPLAY_HTTP_ADDR"] = f"127.0.0.1:{port}"
        local.update({
            "SESSION_URL": "http://127.0.0.1:18081",
            "SCORE_URL": "http://127.0.0.1:18082",
            "LEADERBOARD_URL": "http://127.0.0.1:18083",
            "ADMIN_URL": "http://127.0.0.1:18084",
        })
        processes.append((subprocess.Popen([str(work / name)], cwd=ROOT, env=local,
                                           stdout=log, stderr=subprocess.STDOUT), log))
        if port:
            wait_for_port(port)

    try:
        for name in (REDIS_CONTAINER, KAFKA_CONTAINER):
            assert_equal(command(["docker", "inspect", "-f", "{{.State.Running}}", name]).strip(),
                         "true", name + " running")
        for port in (16379, 19092):
            wait_for_port(port)
        assert_equal(command(["docker", "exec", REDIS_CONTAINER, "redis-cli", "DBSIZE"]).strip(),
                     "0", "disposable Redis DB 0 must be empty before scoring")
        for topic in ("score.events", "score.deadletter"):
            command(["docker", "exec", KAFKA_CONTAINER, "/opt/kafka/bin/kafka-topics.sh",
                     "--bootstrap-server", "localhost:9092", "--create", "--if-not-exists",
                     "--topic", topic, "--partitions", "3", "--replication-factor", "1"], timeout=60)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", PG_PORT))
            except OSError as error:
                raise RuntimeError(f"disposable PostgreSQL port {PG_PORT} is occupied") from error
        evidence["free_kib_before"] = int(command(["df", "-k", str(ROOT)]).splitlines()[-1].split()[3])
        evidence["versions"] = {
            "postgres": command([str(PG_BIN / "postgres"), "--version"]).strip(),
            "go": command([str(GO), "version"], env=env).strip(),
            "redis": "redis:7.4-alpine",
            "kafka": "apache/kafka:3.9.1",
        }
        bins = ("migrate", "gateway", "session-svc", "score-svc", "leaderboard-svc",
                "admin-svc", "outbox-publisher", "stats-worker", "e2e-probe")
        for name in bins:
            command([str(GO), "build", "-o", str(work / name), "./cmd/" + name], env=env, timeout=180)
        command([str(PG_BIN / "initdb"), "-D", str(pg_data), "-U", "miniplay",
                 "--auth=trust", "-E", "UTF8", "--locale=C"], env=env)
        command([str(PG_BIN / "pg_ctl"), "-D", str(pg_data),
                 "-o", f"-p {PG_PORT} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''",
                 "-l", str(work / "pg.log"), "-w", "start"], env=env)
        pg_started = True
        command([str(PG_BIN / "createdb"), "-h", "127.0.0.1", "-p", str(PG_PORT),
                 "-U", "miniplay", "miniplay_full_flag"], env=env)
        evidence["migrations"] = command([str(work / "migrate")], env=env).strip()
        service("session-svc", 18081)
        service("score-svc", 18082)
        service("leaderboard-svc", 18083)
        service("admin-svc", 18084)
        service("outbox-publisher", 0)
        service("stats-worker", 0)
        service("gateway", 18080)

        token = env["MINIPLAY_ADMIN_TOKEN"]
        missing, _ = request("/api/admin/games")
        assert_equal(missing, 401, "missing admin token")
        code, games = request("/api/admin/games", token=token)
        assert_equal(code, 200, "read admin games")
        flag = next(row["flag"] for row in games["games"] if row["id"] == "rhythm")
        assert_equal((flag["doublePoints"], flag["version"]), (False, 1), "initial flag")
        evidence["checks"]["admin_initial"] = {"missing_token_status": missing, "flag": flag}

        def play(user):
            result = json.loads(command([str(work / "e2e-probe"), "-gateway", BASE,
                                         "-user", user, "-game", "rhythm", "-hits", "3"],
                                        env=env, timeout=65))
            result["session"]["body"].pop("token", None)
            return result

        off = play("full-flag-off")
        assert_equal(off["score"]["status"], 200, "off score status")
        assert_equal(off["duplicate"]["status"], 409, "off duplicate")
        assert_equal(off["score"]["body"]["multiplier"], 1, "off multiplier")
        assert_equal(off["frameScore"], off["score"]["body"]["score"], "off live frame")
        evidence["checks"]["flag_off"] = off

        code, changed = request("/api/admin/games/rhythm/double-points", method="PUT",
                                body={"doublePoints": True, "expectedVersion": 1}, token=token)
        assert_equal(code, 200, "toggle response")
        assert_equal((changed["flag"]["doublePoints"], changed["flag"]["version"]),
                     (True, 2), "updated flag")
        time.sleep(5.2)
        on = play("full-flag-on")
        assert_equal(on["score"]["status"], 200, "on score status")
        assert_equal(on["duplicate"]["status"], 409, "on duplicate")
        body = on["score"]["body"]
        assert_equal((body["multiplier"], body["flagVersion"], body["score"]),
                     (2, 2, body["baseScore"] * 2), "doubled response")
        assert_equal(on["frameScore"], body["score"], "doubled live frame")
        evidence["checks"]["flag_on"] = {"toggle": changed, "play": on}

        for _ in range(60):
            counts = sql("SELECT (SELECT COUNT(*) FROM processed_events), (SELECT COUNT(*) FROM event_outbox WHERE published_at IS NOT NULL)")
            if counts == "2|2":
                break
            time.sleep(0.5)
        evidence["checks"]["event_counts"] = counts
        assert_equal(counts, "2|2", "published and processed counts")
        rows = json.loads(sql("SELECT json_agg(row_to_json(s)) FROM (SELECT user_id,score,base_score,multiplier,flag_version FROM scores ORDER BY user_id) s"))
        assert_equal(len(rows), 2, "stored scores")
        assert_equal([(row["user_id"], row["multiplier"], row["flag_version"]) for row in rows],
                     [("full-flag-off", 1, 1), ("full-flag-on", 2, 2)], "stored flag versions")
        for row in rows:
            assert_equal(row["score"], row["base_score"] * row["multiplier"], "SQL score arithmetic")
        stats = json.loads(sql("SELECT json_agg(row_to_json(s)) FROM (SELECT game,accepted,rejected,score_sum FROM daily_stats) s"))
        assert_equal((stats[0]["accepted"], stats[0]["rejected"], stats[0]["score_sum"]),
                     (2, 0, sum(row["score"] for row in rows)), "daily aggregate")
        audit = json.loads(sql("SELECT json_agg(row_to_json(a)) FROM (SELECT action,game,before_value,after_value FROM admin_audit) a"))
        assert_equal(len(audit), 1, "admin audit rows")
        board_status, board = request("/api/leaderboards?game=rhythm&period=all")
        assert_equal(board_status, 200, "public board status")
        redis_board = command(["docker", "exec", REDIS_CONTAINER, "redis-cli", "ZRANGE",
                               "board:rhythm:all", "0", "-1", "WITHSCORES"]).splitlines()
        assert_equal(set(redis_board[::2]), {"full-flag-off", "full-flag-on"}, "Redis board members")
        assert_equal(int(redis_board[redis_board.index("full-flag-on") + 1]), body["score"], "Redis doubled score")
        evidence["checks"]["durability"] = {"scores": rows, "daily_stats": stats,
                                              "audit": audit, "rest_board": board,
                                              "redis_all_time": redis_board}

        test_env = env.copy()
        test_env["MINIPLAY_TEST_REDIS_URL"] = "redis://127.0.0.1:16379/15"
        redis_tests = command([str(GO), "test", "./internal/store", "-run",
                               "TestRedis.*Integration", "-count=1", "-v"], env=test_env, timeout=120)
        passed = [line for line in redis_tests.splitlines() if line.startswith("--- PASS: TestRedis")]
        assert_equal(len(passed), 3, "Redis integration tests")
        evidence["checks"]["redis_tests"] = passed
        evidence["status"] = "passed"
    except Exception as error:
        evidence["status"] = "failed"
        evidence["error"] = f"{type(error).__name__}: {error}"
        evidence["traceback"] = traceback.format_exc(limit=3)
    finally:
        if evidence["status"] == "failed":
            evidence["service_log_tails"] = {}
            for name in ("outbox-publisher", "stats-worker", "gateway", "score-svc"):
                log_path = work / f"{name}.log"
                if log_path.exists():
                    evidence["service_log_tails"][name] = log_path.read_text(errors="replace").splitlines()[-12:]
        for process, log in reversed(processes):
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            log.close()
        if pg_started:
            subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(pg_data), "-m", "fast", "-w", "stop"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        shutil.rmtree(work)
        evidence["free_kib_after"] = int(command(["df", "-k", str(ROOT)]).splitlines()[-1].split()[3])
        evidence["disposable_postgres_stopped"] = not pg_data.exists()
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE.write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps({"status": evidence["status"], "error": evidence.get("error"),
                          "evidence": str(EVIDENCE)}))
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
