"""Once a second: a write (a task comment through POST /notes/task/{id}, as the UI does) and a read through a Task Desk
instance, plus /healthz on the deployed service. Run it against a second instance with its own TASKDESK_CONFIG_DIR and a
throwaway password while switching the Patroni leader: probe.py BASE_URL TEST_TASK_ID PASSWORD_FILE SECONDS
Every comment body starts with "[switchover probe]"; the UI cannot delete them, see README.md for the SQL cleanup."""
import datetime
import re
import sys
import time

import httpx

base, tid, pwfile, secs = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
c = httpx.Client(base_url=base, timeout=8, follow_redirects=True)
r = c.post("/login", data={"password": open(pwfile).read()}); assert r.status_code == 200, r.status_code
csrf = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/board").text).group(1)
i = 0; end = time.time() + secs
while time.time() < end:
    t0 = time.time(); now = datetime.datetime.now().strftime("%H:%M:%S")
    try:
        w = c.post(f"/notes/task/{tid}", data={"body": f"[switchover probe] {now} #{i}"},
                   headers={"X-CSRF-Token": csrf, "HX-Request": "true"}); ws = w.status_code
        if ws == 200: i += 1
    except Exception as e: ws = type(e).__name__
    try: rs = c.get("/board/columns").status_code
    except Exception as e: rs = type(e).__name__
    try: hs = httpx.get("http://127.0.0.1:8787/healthz", timeout=8).status_code
    except Exception as e: hs = type(e).__name__
    print(now, f"write={ws} read={rs} prod_healthz={hs} took={time.time()-t0:.2f}", flush=True)
    time.sleep(max(0, 1 - (time.time() - t0)))
