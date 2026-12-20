#!/usr/bin/env bash
# Start a throwaway PostgreSQL for one CI job and export its DSNs to $GITHUB_ENV.
# Self-hosted runner (agent07, user ghrunner, no Docker, no sudo): a temporary cluster from the host's
# /usr/lib/postgresql/<v>/bin on a free port, data and socket under $RUNNER_TEMP. The host's own
# PostgreSQL on 5432 (Patroni) and the live Task Desk on 8787 are never touched.
# GitHub-hosted runner (no host binaries for that version): the postgres:<v> image, as before.
set -euo pipefail
v=${1:?postgres major version}
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
bin=/usr/lib/postgresql/$v/bin
if [ -x "$bin/initdb" ]; then
  d=$RUNNER_TEMP/pg$v
  rm -rf "$d"; mkdir -p "$d"
  printf 'postgres\n' > "$d/pw"
  "$bin/initdb" -D "$d/data" -U postgres --pwfile="$d/pw" -A scram-sha-256 -E UTF8 --locale=C.UTF-8 >/dev/null
  "$bin/pg_ctl" -D "$d/data" -l "$d/log" -w -o "-p $port -k $d -c listen_addresses=127.0.0.1" start >/dev/null
  echo "PG_STOP=$bin/pg_ctl -D $d/data -m immediate stop" >> "$GITHUB_ENV"
else
  docker run -d --name "ci-pg$v-$port" -e POSTGRES_PASSWORD=postgres -p "127.0.0.1:$port:5432" "postgres:$v" >/dev/null
  for _ in $(seq 1 60); do pg_isready -q -h 127.0.0.1 -p "$port" && break; sleep 1; done
  echo "PG_STOP=docker rm -f ci-pg$v-$port" >> "$GITHUB_ENV"
fi
pg_isready -h 127.0.0.1 -p "$port"
echo "PG_PORT=$port" >> "$GITHUB_ENV"
echo "PG_BASE=postgresql://postgres:postgres@127.0.0.1:$port" >> "$GITHUB_ENV"
