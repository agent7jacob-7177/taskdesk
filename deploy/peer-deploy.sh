#!/bin/bash
# Fallback-copy deploy (task 615). Installed by install.sh as ~/.local/bin/taskdesk-peer-deploy and run on the
# fallback host as the FORCED COMMAND of the primary's deploy key, so that key can do nothing else:
#   command="/home/user/.local/bin/taskdesk-peer-deploy",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 ...
# The primary's install.sh calls it after its own deploy passed the smoke:
#   tar -C ~/.config/taskdesk -c password.hash session.key | ssh -i ~/.ssh/taskdesk_peer_ed25519 <peer> deploy <commit>
# It installs the two login files from stdin (one password and one session secret for both copies, so a session
# cookie stays valid when task-desk.local moves), then runs the install.sh and smoke.sh of <commit> itself, so
# this host deploys exactly what the primary runs, with the same smoke and automatic rollback.
set -euo pipefail
# All in one function: bash parses it whole before running, so install.sh replacing this file mid-run is safe.
main() {
  read -r verb ref extra <<<"${SSH_ORIGINAL_COMMAND:-${*:-}}" || true
  if [ "${verb:-}" != deploy ] || [ -n "${extra:-}" ] || ! [[ "${ref:-}" =~ ^[0-9a-f]{7,40}$ ]]; then
    echo "usage: deploy <commit sha>" >&2
    exit 2
  fi
  APP=${TASKDESK_APP_DIR:-$HOME/.local/share/taskdesk}
  CFG=${TASKDESK_CONFIG_DIR:-$HOME/.config/taskdesk}
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT

  # Login files: only these two names are extracted; an empty stdin leaves the current ones in place.
  if [ ! -t 0 ]; then
    tar -x -C "$TMP" --no-same-owner --no-same-permissions -f - password.hash session.key 2>/dev/null || true
  fi
  install -d -m 700 "$CFG"
  for f in password.hash session.key; do
    if [ -s "$TMP/$f" ] && ! cmp -s "$TMP/$f" "$CFG/$f"; then
      install -m 600 "$TMP/$f" "$CFG/$f"
      echo "peer: updated $f"
    fi
  done

  [ -d "$APP/.git" ] || { echo "peer: $APP is not a checkout; bootstrap it once with deploy/install.sh" >&2; exit 1; }
  git -C "$APP" fetch -q origin
  git -C "$APP" cat-file -e "$ref^{commit}"
  mkdir -p "$TMP/deploy"
  git -C "$APP" show "$ref:deploy/install.sh" > "$TMP/deploy/install.sh"
  git -C "$APP" show "$ref:deploy/smoke.sh" > "$TMP/deploy/smoke.sh"
  TASKDESK_PEER=1 bash "$TMP/deploy/install.sh" "$ref"
}
main "$@"
exit $?
