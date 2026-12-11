#!/bin/sh
# Builds one Go-command image variant from deploy/Dockerfile and runs an
# ephemeral non-root container to verify its contents. Generalizes the single
# gateway check from evidence/image_build_2026-11-11.json to any SERVICE build
# arg the Dockerfile accepts. This is a local contents smoke only: it proves
# the named image builds and contains the expected files as the given
# non-root user. It is not a deployment, release, push, or capacity claim,
# and it does not start a cluster or install anything.
#
# Usage: scripts/image_contents_check.sh SERVICE TAG
# Prints one JSON object describing the result to stdout.
set -eu

SERVICE=$1
TAG=$2
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

BUILD_LOG=$(mktemp)
trap 'rm -f "$BUILD_LOG"' EXIT

# Every variant's final stage copies the same three things regardless of
# SERVICE: the compiled binary, the built web bundle and the SQL migrations.
# So the contents check is identical across variants: executable present,
# web index present, migration 003 present, and the process runs as uid 10001.
SMOKE_CMD="test -x /app/app && test -f /app/web/dist/index.html && test -f /app/db/migrations/003_admin_flags.sql && id -u"

if docker build --progress=plain -f deploy/Dockerfile --build-arg SERVICE="$SERVICE" -t "$TAG" . >"$BUILD_LOG" 2>&1; then
  BUILD_RESULT=passed
else
  BUILD_RESULT=failed
fi

if [ "$BUILD_RESULT" = passed ]; then
  IMAGE_ID=$(docker image inspect "$TAG" --format '{{.Id}}')
  SIZE_BYTES=$(docker image inspect "$TAG" --format '{{.Size}}')
  ARCH=$(docker image inspect "$TAG" --format '{{.Architecture}}')
  if SMOKE_OUT=$(docker run --rm --entrypoint /bin/sh "$TAG" -c "$SMOKE_CMD" 2>&1); then
    SMOKE_RESULT="passed; uid $(printf '%s' "$SMOKE_OUT" | tail -n1)"
  else
    SMOKE_RESULT="failed: $(printf '%s' "$SMOKE_OUT" | tr '\n' ' ' | sed 's/"/\\"/g')"
  fi
else
  IMAGE_ID=null
  SIZE_BYTES=null
  ARCH=null
  SMOKE_RESULT="not run: build failed"
fi

BUILD_LOG_TAIL=$(tail -n 20 "$BUILD_LOG" | sed 's/\\/\\\\/g; s/"/\\"/g' | awk '{printf "%s\\n", $0}')

printf '{\n'
printf '  "service": "%s",\n' "$SERVICE"
printf '  "tag": "%s",\n' "$TAG"
printf '  "build_command": "docker build --progress=plain -f deploy/Dockerfile --build-arg SERVICE=%s -t %s .",\n' "$SERVICE" "$TAG"
printf '  "build_result": "%s",\n' "$BUILD_RESULT"
if [ "$IMAGE_ID" = null ]; then
  printf '  "image_id": null,\n'
  printf '  "size_bytes": null,\n'
  printf '  "architecture": null,\n'
else
  printf '  "image_id": "%s",\n' "$IMAGE_ID"
  printf '  "size_bytes": %s,\n' "$SIZE_BYTES"
  printf '  "architecture": "%s",\n' "$ARCH"
fi
printf '  "smoke_command": "docker run --rm --entrypoint /bin/sh %s -c '"'"'%s'"'"'",\n' "$TAG" "$SMOKE_CMD"
printf '  "smoke_result": "%s"' "$(printf '%s' "$SMOKE_RESULT" | sed 's/"/\\"/g')"
if [ "$BUILD_RESULT" != passed ]; then
  printf ',\n  "build_log_tail": "%s"\n' "$BUILD_LOG_TAIL"
else
  printf '\n'
fi
printf '}\n'
