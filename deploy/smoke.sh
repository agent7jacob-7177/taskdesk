#!/bin/bash
# Read-only smoke check of a running Task Desk (task 890). Usage: deploy/smoke.sh [BASE_URL]
# (default http://127.0.0.1:8787). Only GET requests, so it never writes to the database.
#   /healthz             200 (the app answers and reaches the database)
#   /login               the login page: 200 with a password field, or 303 home (open LAN mode signs
#                        loopback in, task 947)
#   /board /list /projects /wiki /graph /graph/now /graph/inout /graph/lanes /graph/clock /graph/clock/wall /scheduled
#   /live /live/wall /finance/usage /finance/efficiency /finance/planned
#                        (/scheduled and the /graph/* views may 404 on an older build; /finance/usage is titled
#                        "Finance" on a build before task 2713)
#                        (/graph, /graph/inout and /graph/lanes are pages on an older build and redirect since tasks 2684, 2776)
#                        200 for a signed-in session and the page's own title (the Graph views are titled
#                        "<main agent> now" and so on, after the registry's main agent: any name matches; page bodies are not
#                        searched for error words: task texts may contain them; install.sh checks the
#                        service journal for tracebacks instead). Run it on the Task Desk host: open LAN mode signs
#                        loopback requests in; with TASKDESK_OPEN_LAN=0 these redirect to /login and fail.
#   /finance/risk /finance/paths
#                        303 to /finance/planned (their own pages, 200, on an older build)
#   /tasks               303 to /board (until the Needs you page is built, then 200), or 404 on an older build
#   /find?q=             200 with JSON (pages, tasks, projects, wiki); 404 = not in this build
#   /api/summary         200 with JSON (needs_you, questions, build, server_time); 404 = not in this build
# Exit 0 when every check passed, 1 otherwise; prints one line per check.
set -uo pipefail
BASE=${1:-http://127.0.0.1:8787}
BODY=$(mktemp)
trap 'rm -f "$BODY"' EXIT
fail=0

get() {  # $1 path -> sets code, loc; body in $BODY
  local out
  out=$(curl -s -m 15 -o "$BODY" -w '%{http_code} %{redirect_url}' "$BASE$1") || out="000 "
  code=${out%% *}
  loc=${out#* }
}

check() {  # $1 name, $2 0|1 ok, $3 detail
  if [ "$2" = 1 ]; then echo "smoke ok   $1 ($3)"; else echo "smoke FAIL $1 ($3)"; fail=1; fi
}

get /healthz
check /healthz "$([ "$code" = 200 ] && echo 1 || echo 0)" "HTTP $code"

get /api/summary
if [ "$code" = 200 ] && grep -q '"needs_you"' "$BODY"; then
  check /api/summary 1 "HTTP 200, JSON"
elif [ "$code" = 404 ]; then
  check /api/summary 1 "404: not in this build, skipped"
else
  check /api/summary 0 "HTTP $code ${loc}"
fi

get /login
if [ "$code" = 200 ] && grep -q 'name="password"' "$BODY"; then
  check /login 1 "login form"
elif [ "$code" = 303 ] && [ "${loc%/}" = "${BASE%/}" ]; then
  check /login 1 "303 home: open LAN session"
else
  check /login 0 "HTTP $code ${loc}"
fi

for page in "/board:Board" "/list:List" "/projects:Projects" "/wiki:Wiki" "/graph:Graph" "/live:Live flow" "/live/wall:Live flow wall" "/calendar:Calendar" "/calendar/agenda:Calendar" "/scheduled:Scheduled" "/finance:Finance" "/finance?by=model:Finance" "/finance/usage:(Usage|Finance)" "/finance/efficiency:Finance" "/finance/planned:Finance" \
            "/graph/now:[^<]+ now" "/graph/inout:[^<]+ week" "/graph/lanes:[^<]+ lanes" \
            "/graph/clock:[^<]+ clock" "/graph/clock/wall:[^<]+ clock wall"; do
  path=${page%%:*}
  title=${page#*:}
  get "$path"
  if [ "$code" = 404 ] && { [ "$path" = /scheduled ] || [ "$path" = /calendar/agenda ]; }; then
    check "$path" 1 "404: not in this build, skipped"
  elif [ "$code" = 404 ] && { [ "$path" = /live ] || [ "$path" = /live/wall ] || [ "$path" = /finance/efficiency ] || [ "$path" = /finance/planned ]; }; then
    check "$path" 1 "404: not in this build, skipped"
  elif [ "$code" = 404 ] && [ "${path#/graph/}" != "$path" ]; then
    # The flow views (tasks 1030, 1031) are newer than some commits this script judges on a rollback.
    check "$path" 1 "404: not in this build, skipped"
  elif [ "$code" = 303 ] && [ "$path" = /graph ] && [ "${loc%/live}" != "$loc" ]; then
    check "$path" 1 "303 redirect to $loc"
  elif [ "$code" = 303 ] && { [ "$path" = /graph/inout ] || [ "$path" = /graph/lanes ]; }; then
    check "$path" 1 "303 redirect to $loc"
  elif [ "$code" != 200 ]; then
    check "$path" 0 "HTTP $code ${loc}"
  elif ! grep -qE "<title>${title}[^<]*Task Desk</title>" "$BODY"; then
    check "$path" 0 "title '$title · Task Desk' missing"
  else
    check "$path" 1 "HTTP 200, $(wc -c < "$BODY") bytes"
  fi
done

# Risk and Paths are one page, Planned (task 2797): 303 to it; an older build serves the two pages.
for path in /finance/risk /finance/paths; do
  get "$path"
  if [ "$code" = 303 ] && [ "${loc%/finance/planned}" != "$loc" ]; then
    check "$path" 1 "303 to $loc"
  elif [ "$code" = 200 ] && grep -qE "<title>Finance[^<]*Task Desk</title>" "$BODY"; then
    check "$path" 1 "HTTP 200: a build before Planned"
  else
    check "$path" 0 "HTTP $code ${loc}"
  fi
done

get /tasks
case "$code:$loc" in
  303:*/board) check /tasks 1 "303 to /board" ;;
  200:*)
    if grep -qE "<title>Tasks[^<]*Task Desk</title>" "$BODY"; then
      check /tasks 1 "HTTP 200, $(wc -c < "$BODY") bytes"
    else
      check /tasks 0 "title 'Tasks · Task Desk' missing"
    fi ;;
  404:*) check /tasks 1 "404: not in this build, skipped" ;;
  *) check /tasks 0 "HTTP $code ${loc}" ;;
esac

get /wall
case "$code:$loc" in
  303:*turns=1*) check /wall 1 "303 to a wall view" ;;
  404:*) check /wall 1 "404: not in this build, skipped" ;;
  *) check /wall 0 "HTTP $code ${loc}" ;;
esac

for api in "/live/data" "/live/version" "/find?q="; do
  get "$api"
  if [ "$code" = 404 ]; then
    check "$api" 1 "404: not in this build, skipped"
  elif [ "$code" = 200 ]; then
    check "$api" 1 "HTTP 200, JSON"
  else
    check "$api" 0 "HTTP $code ${loc}"
  fi
done
exit $fail
