#!/bin/bash
# Install or update Task Desk on this host as a systemd user service. Run from any checkout:
#   deploy/install.sh [GIT_REF]     (default origin/main)
# The service runs from its own checkout in ~/.local/share/taskdesk, so work in ~/Code/taskdesk never
# changes what is running. Prints the previous commit, which is the argument for a manual rollback.
# A new install runs deploy/setup.sh first (database, logins; it calls this script last). On an upgrade the schema
# owner applies the pending migrations before this script: python3 db/apply.py --dsn ... (task 1656).
#
# Task 890: after the restart, deploy/smoke.sh checks the running app read-only (GET only: /healthz, the
# login page, board/list/projects/wiki for a signed-in session) and the service journal is searched for a
# Traceback since the restart. If either fails, the previous commit is deployed again and checked, and the
# script exits 1 ("ROLLED BACK"). TASKDESK_NO_ROLLBACK=1 keeps the failed build running for debugging.
#
# A second, throwaway instance (to test a deploy or the rollback without touching the live one):
#   TASKDESK_APP_DIR=~/.local/share/taskdesk-staging TASKDESK_UNIT=taskdesk-staging TASKDESK_PORT=8797 \
#     deploy/install.sh <ref>
# It uses the same database and config as the live app (the smoke only reads); a new APP_DIR is cloned from
# TASKDESK_SRC (default: the origin of the checkout this script is in). Remove it afterwards:
#   systemctl --user disable --now taskdesk-staging; rm ~/.config/systemd/user/taskdesk-staging.service; rm -rf <dir>
#
# The live unit on the primary host (not a staging instance, not a fallback copy) also installs and enables
# taskdesk-attach-prune.timer (weekly, Mondays 05:30; task 997).
# Fallback copies (task 615): after the live unit deployed and passed the smoke, the same commit is deployed on
# every peer listed for this host in ~/.config/taskdesk/peers (format: deploy/peers.example; TASKDESK_PEERS="t1 t2" overrides,
# TASKDESK_PEERS= skips). Each peer gets this host's password.hash and session.key (one login for both copies)
# and runs that commit's own install.sh + smoke with rollback, through ~/.local/bin/taskdesk-peer-deploy, the
# forced command of the key ~/.ssh/taskdesk_peer_ed25519. Exit 3 = this host deployed, a peer failed.
set -euo pipefail
# uv lives in ~/.local/bin, which a non-interactive ssh session (a remote deploy, the peer forced command) lacks.
export PATH="$HOME/.local/bin:$PATH"
REF=${1:-origin/main}
APP=${TASKDESK_APP_DIR:-$HOME/.local/share/taskdesk}
UNIT=${TASKDESK_UNIT:-taskdesk}
PORT=${TASKDESK_PORT:-8787}
HERE=$(cd "$(dirname "$0")" && pwd)
PEERS=""
if [ "$UNIT" = taskdesk ] && [ -z "${TASKDESK_PEER:-}" ]; then  # read before the checkout below changes the file
  PEERS=${TASKDESK_PEERS-$(awk -v h="$(hostname)" '$1 == h {print $2}' "${TASKDESK_CONFIG_DIR:-$HOME/.config/taskdesk}/peers" 2>/dev/null || true)}
fi
SMOKE=$(mktemp)
trap 'rm -f "$SMOKE" "$SMOKE.unit"' EXIT

if [ ! -d "$APP/.git" ]; then
  git clone -q "${TASKDESK_SRC:-$(git -C "$HERE/.." remote get-url origin)}" "$APP"
fi
cd "$APP"
before=$(git rev-parse HEAD)
git fetch -q origin
# One copy of the smoke script judges both the new build and the rollback: the target ref's, because it knows what
# the new build changed (a page that redirects now) and has to accept the build before it. The script next to this
# one belongs to the running build when this is run from $APP; it is used only when the target has none.
git show "$REF:deploy/smoke.sh" > "$SMOKE" 2>/dev/null || cp "$HERE/smoke.sh" "$SMOKE"

deploy() {  # check out $1, install, restart, wait for /healthz; returns 1 on any failed step
  git checkout -q --detach "$1" || return 1
  uv sync -q --frozen --no-dev || return 1
  if [ "$UNIT" = taskdesk ]; then
    install -D -m 644 deploy/taskdesk.service "$HOME/.config/systemd/user/taskdesk.service" || return 1
    # Task 997: the weekly attachment prune is for the primary only (a fallback copy has no files), and an older
    # commit being rolled back to may not have the files.
    if [ -z "${TASKDESK_PEER:-}" ] && [ -f deploy/taskdesk-attach-prune.timer ]; then
      install -D -m 644 deploy/taskdesk-attach-prune.service "$HOME/.config/systemd/user/taskdesk-attach-prune.service" || return 1
      install -D -m 644 deploy/taskdesk-attach-prune.timer "$HOME/.config/systemd/user/taskdesk-attach-prune.timer" || return 1
    fi
    install -D -m 755 deploy/taskdesk-password "$HOME/.local/bin/taskdesk-password" || return 1
    if [ -f deploy/peer-deploy.sh ]; then
      install -D -m 755 deploy/peer-deploy.sh "$HOME/.local/bin/taskdesk-peer-deploy" || return 1
    fi
  else
    sed -e "s#%h/.local/share/taskdesk#$APP#g" -e "s/--port 8787/--port $PORT/" \
        -e "s/^Description=Task Desk/Description=Task Desk ($UNIT, not live)/" deploy/taskdesk.service > "$SMOKE.unit" &&
      install -D -m 644 "$SMOKE.unit" "$HOME/.config/systemd/user/$UNIT.service" || return 1
  fi
  systemctl --user daemon-reload || return 1
  systemctl --user enable -q "$UNIT.service" || return 1
  if [ "$UNIT" = taskdesk ] && [ -z "${TASKDESK_PEER:-}" ] && [ -f deploy/taskdesk-attach-prune.timer ]; then
    systemctl --user enable -q --now taskdesk-attach-prune.timer || return 1
  fi
  started=$(date +%s)
  systemctl --user restart "$UNIT.service" || return 1
  code=000
  for _ in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/healthz" || true)
    [ "$code" = 200 ] && break
    sleep 1
  done
  echo "taskdesk $(git rev-parse --short HEAD) on :$PORT (was $(git rev-parse --short "$before")): /healthz $code"
}

smoke() {  # read-only checks of the running app, plus no Traceback in its journal since the restart
  local ok=0
  bash "$SMOKE" "http://127.0.0.1:$PORT" || ok=1
  sleep 1
  # into a variable first: with pipefail, `journalctl | grep -q` reports the SIGPIPE, not the match
  local log
  log=$(journalctl --user -u "$UNIT.service" --since "@$started" --no-pager -o cat 2>/dev/null || true)
  if grep -q 'Traceback' <<<"$log"; then
    echo "smoke FAIL journal (Traceback since the restart):"
    grep -A3 'Traceback' <<<"$log" | head -8
    ok=1
  else
    echo "smoke ok   journal (no Traceback since the restart)"
  fi
  return $ok
}

deploy_peers() {  # same commit on each fallback copy; returns 1 if any failed
  local sha rc=0 peer
  sha=$(git rev-parse HEAD)
  for peer in $PEERS; do
    echo "peer $peer: deploying $(git rev-parse --short HEAD)"
    if tar -C "${TASKDESK_CONFIG_DIR:-$HOME/.config/taskdesk}" -c password.hash session.key |
        ssh -i "$HOME/.ssh/taskdesk_peer_ed25519" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 \
            "$peer" deploy "$sha" 2>&1 | sed "s/^/peer $peer: /"; then
      echo "peer $peer: ok"
    else
      echo "PEER $peer FAILED (this host is deployed; the peer keeps or rolled back to its previous build)"
      rc=1
    fi
  done
  return $rc
}

started=$(date +%s)
if deploy "$REF" && smoke; then
  echo "DEPLOYED $(git rev-parse --short HEAD) (previous $(git rev-parse --short "$before"))"
  deploy_peers || exit 3
  exit 0
fi
failed=$(git rev-parse --short HEAD)
if [ "${TASKDESK_NO_ROLLBACK:-0}" = 1 ]; then
  echo "DEPLOY OR SMOKE FAILED on $failed; TASKDESK_NO_ROLLBACK=1, leaving it running"
  exit 1
fi
if [ "$(git rev-parse HEAD)" = "$before" ]; then
  echo "DEPLOY OR SMOKE FAILED on $failed, which is also the previous commit: nothing to roll back to"
  exit 1
fi
echo "DEPLOY OR SMOKE FAILED on $failed: rolling back to $(git rev-parse --short "$before")"
if deploy "$before" && smoke; then
  echo "ROLLED BACK to $(git rev-parse --short HEAD) (failed build $failed); smoke ok"
else
  echo "ROLLED BACK to $(git rev-parse --short HEAD) (failed build $failed); SMOKE STILL FAILING, check by hand"
fi
exit 1
