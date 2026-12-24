# Live-socket failure on kind: diagnostic rerun protocol

Committed alone, before the runner, the dependency manifest and any cluster run under it. Written on
24 December 2026 by the same author who will run it, after reading the 11 December kind evidence, the
12 December code-level hypothesis and the 16 December probe change, and after noticing that the chart
caps the gateway and session-svc at 128 Mi of memory and sets no CPU limits. No run of the 16 December
probe has been seen by anyone. The interpretation rules below are fixed now so the outcome cannot pick
them.

## Question

At the 11 December middle rung (about 50 runs/s in total from two probe pods), what error do the failing
live-board dials actually receive, and does any MiniPlay pod restart or get OOM-killed while it happens?

## What this is and is not

- **Unscored diagnostic.** The system does not pass or fail here. The 11 December results stay as
  recorded and are not rescored.
- **Not a capacity or HPA claim**, except under phase 3's own rule. One laptop, one kind node, the load
  generator on the machine under test, synthetic users.
- **An approximation of the 11 December rung, not a replay.** That evidence recorded pods, requested rate
  and duration, but not the probe's other flags or the dependency images, so those are chosen below.

## Set-up

- Free disk at least 20 GiB at start, or the attempt is **invalid** and nothing runs. Nothing is deleted to
  make room.
- A fresh kind cluster named `miniplay-diag` (kind v0.33.0, its default node image).
- All nine images (`gateway`, `session-svc`, `score-svc`, `leaderboard-svc`, `admin-svc`,
  `outbox-publisher`, `stats-worker`, `migrate`, `load-probe`) built with `deploy/Dockerfile` from the
  runner's commit, tagged `diag-20261224`, loaded with `kind load docker-image`. Nothing is pushed.
- metrics-server from its upstream release manifest with `--kubelet-insecure-tls`; version recorded.
- Dependencies in namespace `miniplay-deps` from a manifest committed with the runner: PostgreSQL 16,
  Redis 7.4 and Kafka 3.9.1, the last behind a Service named `redpanda` because `values-kind.yaml`
  expects that name. A Secret `miniplay-local` holds generated local-only values.
- The chart from the runner's commit with `values-kind.yaml`, overriding only `image.tag`.

## Phase 1 — the rung

Two load-probe pods start together, each `--rate 30 --duration 150s` against
`http://miniplay-gateway.miniplay.svc.cluster.local:8080`, all other flags at their defaults, with distinct
`--prefix` values. Recorded:

- each probe's JSON report, including `errorDetails`;
- for every pod in namespace `miniplay`, `restartCount` and `lastState.terminated` (reason and finish
  time) before and after;
- `kubectl top pod` for namespace `miniplay` every 10 seconds during the rung;
- namespace events, and the HPA status before and after.

## Interpretation rules (fixed now)

- **R1 — not reproduced.** If `live_connect` has fewer than 1% errors of the runs started, the failure
  did not reproduce, and no cause is claimed.
- **R2 — memory kill established.** Only if some MiniPlay pod's `lastState.terminated.reason` is
  `OOMKilled` with a finish time inside the rung, **and** more than half of `live_connect` error details
  are connection-level (no HTTP status: refused, reset, EOF, timeout), as an endpoint disappearing would
  produce.
- **R3 — service-side refusal established.** If more than half of `live_connect` error details carry an
  HTTP status. The status and body name the layer: a 503 "live board unavailable" comes from
  leaderboard-svc's dependency read, a 502 from the gateway's proxy, a 429 from a rate limit.
- **R4 — otherwise** the errors are named as recorded, and no cause is claimed.

## Phase 2 — conditional on R2

Only if R2 holds: raise the memory limit of each OOM-killed deployment to four times its chart value with
`--set`, change nothing else, and run the phase 1 rung once more. Report both runs' `live_connect` errors.
One run each is an observation, not proof of a fix. If R2 does not hold, phase 2 does not run.

## Phase 3 — HPA scale attempt, conditional

Only if the last rung run had `live_connect` errors under 1% of runs started: raise the total rate in
steps of 60, 90 and 120 runs/s (two pods, 150 s each), stopping after the first step whose
`live_connect` errors exceed 5% or once the HPA's desired replicas exceed 1. A **scale event is claimed
only if** `kubectl get hpa` shows desired replicas above 1, the `miniplay-score-svc` Deployment's
replicas rise, and a `SuccessfulRescale` event is captured.

## Clean-up and evidence

The kind cluster is deleted at the end. The runner writes `evidence/kind_live_socket_diag_<date>.json`
with the commit, this protocol's SHA-256, tool versions, free disk at start and end, each probe report,
the pod state before and after, the samples, the events and the rule each phase met.
