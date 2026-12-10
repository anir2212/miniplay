# Full-stack double-points check (7 December 2026)

This protocol is fixed before the first run. It checks the M6 flag against the real
M3 event path on one Mac. The inputs are synthetic and the demo admin token does
not represent a real person's identity.

## Setup

- Use a new disposable PostgreSQL 18 database on loopback, with migrations 001–003.
- Use fresh Redis 7.4 and Kafka 3.9.1 containers bound to loopback. Do not touch
  the everyday PostgreSQL on port 5432 or unrelated containers.
- Run the real gateway, session, score, leaderboard and admin binaries, plus the
  outbox publisher and stats worker. Use a new secret and token for this run.
- Use a five-second flag cache TTL. Record the exact Git commit, component
  versions, container names, test command, disk reading and cleanup outcome.

## Fixed sequence and pass criteria

1. The admin endpoint rejects a missing token. Read the initial rhythm flag:
   `doublePoints=false`, version 1.
2. Submit a rhythm run through the public gateway with the unchanged
   `cmd/e2e-probe`; its session, score, duplicate response and live frame work.
   The stored row has multiplier 1 and the base score equals the accepted score.
3. Turn double points on through the authenticated admin endpoint, using the
   version read in step 1. Wait more than one cache TTL, then submit another
   rhythm run through the same gateway. The response, stored row and live frame
   agree on `score = base_score * 2`, multiplier 2 and version 2.
4. After the worker catches up, both accepted runs appear exactly once in SQL
   `processed_events` and the daily aggregate. Their outbox rows are published,
   the Redis all-time board and public REST board show the doubled score, and
   the admin audit has one off-to-on row. No score breaks the SQL arithmetic
   constraint.
5. Rerun the three Redis opt-in integration tests against disposable Redis
   database 15. Record exact pass, skip and failure counts.

Save machine-readable evidence, including failed criteria. A partial run is a
partial result, never silently a pass. This is functional evidence for one
local topology, not a production, security, accessibility or load result.
