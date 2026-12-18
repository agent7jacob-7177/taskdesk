"""Review server: the real app on live data through the read-only service, login and CSRF overridden.
Run from a taskdesk checkout: uv run uvicorn --app-dir $TMPDIR/sg devapp:app --host 127.0.0.1 --port 8799"""
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("TASKDESK_DSN", "service=agent_db_ro")
from taskdesk import auth, deps  # noqa: E402
from taskdesk.app import create_app  # noqa: E402

app = create_app()
app.dependency_overrides[deps.require_login] = auth.login_user  # the registry's login_user, as a real login gives
app.dependency_overrides[deps.csrf_protect] = lambda: None
