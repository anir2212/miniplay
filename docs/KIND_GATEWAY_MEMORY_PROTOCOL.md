# Gateway memory limit on kind: follow-up protocol

Committed alone, before its runner and before any run under it. Written on 24 December 2026 by the
same author, **after** seeing the result of `docs/KIND_LIVE_SOCKET_DIAGNOSTIC_PROTOCOL.md`'s first
valid run (`evidence/kind_live_socket_diag_2026-12-24.json`). That run reproduced the failure at the
~60 runs/s rung: 1,734 `live_connect` errors in 9,002 runs, and the gateway pod OOM-killed four times
at its 128 Mi limit. Its frozen rules gave **R4, cause not established**, because 1,407 error details
overflowed the probe's eight-detail sample, so its phase 2 never ran. That verdict stands. This is a
separate check, chosen with that result in view, and it is labelled as such.

## Question

With only the gateway's memory limit raised from 128 Mi to 512 Mi (four times, the value the earlier
protocol's phase 2 would have used), does the same rung stop OOM-killing the gateway and stop failing?

## Set-up

Identical to the earlier protocol's set-up, with one change: `--set
gateway.resources.limits.memory=512Mi`. Same nine images (tag `diag-20261224`, same image IDs), same
dependency manifest, same chart and values, same fresh cluster procedure, and the same rung: two probe
pods, each `--rate 30 --duration 150s`, other flags at their defaults. Free disk at least 20 GiB at start,
or the attempt is invalid.

## Criteria (counts only; the probe's error-detail sample is not used)

- **G1 — gateway survived.** No gateway pod's restart count rose during the rung, and none has an
  `OOMKilled` last termination inside it.
- **G2 — live sockets opened.** `live_connect` errors are under 1% of runs started.
- **G3 — scores accepted.** `score` errors are under 1% of score attempts (ok plus errors).

## Verdicts

- **supported** — G1, G2 and G3 all hold. The 128 Mi gateway limit is then supported as the cause of
  this rung's failure on this set-up: one run with the old limit and one with the new, same author, one
  laptop. This is not a capacity claim.
- **not supported** — G1 holds but G2 or G3 fails: memory was not the whole explanation.
- **inconclusive** — G1 fails: the gateway was still killed at 512 Mi, so this check cannot separate the
  limit from the load.

The first run is the result; it is not retuned or rerun under this protocol.

## Then, only if supported: HPA scale attempt

Raise the total rate in steps of 60, 90 and 120 runs/s (two pods, 150 s each) with the same 512 Mi
gateway limit, stopping after the first step whose `live_connect` errors exceed 5% of runs started or
once the HPA's desired replicas exceed 1. A **scale event is claimed only if** `kubectl get hpa` shows
desired replicas above 1, the `miniplay-score-svc` Deployment's replicas rise, and a `SuccessfulRescale`
event is captured. Otherwise no scale event is claimed, and the highest score-svc CPU seen is reported.

## Clean-up and evidence

The cluster is deleted at the end. Evidence: `evidence/kind_gateway_memory_<date>.json`, with the
commit, this protocol's SHA-256, the earlier evidence file's SHA-256, everything the earlier runner
records per rung, and each criterion's measured values.
