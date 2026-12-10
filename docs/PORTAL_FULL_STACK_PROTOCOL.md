# React portal on the local full stack (9 December 2026)

Commit this protocol alone before implementing its runner or starting a scored
browser run. The 6 November portal browser check used a Redis stand-in; the
7–8 December full-stack flag check called the admin API without a browser.
This check joins those paths on one Mac with synthetic users.

## Fixed setup and invalidity rules

- Use a fresh disposable PostgreSQL 18 database on loopback port 55436. Use
  the already cached Redis 7.4 and Kafka 3.9.1 images in new containers named
  `miniplay-redis-portal-20261209` and `miniplay-kafka-portal-20261209`, exposed
  only on loopback ports 16379 and 19092. Do not pull images, alter unrelated
  containers, or touch PostgreSQL port 5432. Start only if at least 6 GiB is
  free and record free disk before and after. The owner explicitly permitted
  work below the workspace's older 8 GiB floor on 9 December.
- Run migrations 001–003, the real gateway, session, score, leaderboard and
  admin binaries, the outbox publisher and the stats worker with new per-run
  HMAC and admin secrets. Use a five-second flag cache TTL and the current web
  production build.
- To populate the portal's flagged-runs view, use the existing guarded
  `cmd/portal-check-backend -seed 40` command **only in seed mode**, then run
  the unchanged `abuse-scan` once. Those 80 authored runs and their aggregate
  rows are inserted directly and are excluded from the Kafka-path criterion.
  Never start that command as a server or include its Redis stand-in in the
  gateway path.
- Run the unchanged `web/e2e-admin/portal.spec.ts` three-test Playwright suite
  against the real gateway in headless local Chrome. Save its browser JSON and
  screenshots under a new evidence label. Preserve every failed attempt.

## Acceptance criteria

1. The browser suite passes all three tests: unauthenticated admin requests
   stay refused, portal flag toggles and explanations follow their versioned
   rule, and the game page shows the multiplier applied to a played run.
2. After Playwright, every accepted `browser-*` score row obeys
   `score = base_score * multiplier`; each has exactly one published outbox
   event and one processed event. A duplicate or missing event fails. The
   real worker's `daily_stats` total must include those scores exactly once
   above the 80 directly seeded runs.
3. The Redis all-time board and public REST board include the browser run
   whose score was doubled, and the admin audit records the portal's flag
   changes. The portal must read the real admin service, not the stand-in.
4. The runner records versions, commit, service/container names, browser
   counts, SQL/Redis/REST counts and cleanup, without recording secrets or
   session tokens. It stops only its own processes, containers and disposable
   PostgreSQL directory.

An absent dependency, port collision, missing Chrome, failed seed, or failure
to prove the real path invalidates the run before Playwright. A Playwright or
post-browser criterion failure is a failed run, not silently retuned. This is
one local functional test, not a load, production security, accessibility,
real-player or deployment claim.
