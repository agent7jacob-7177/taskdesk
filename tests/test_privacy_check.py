"""The public privacy check (scripts/privacy_check.py, task 1659): its self-test and the binary allow list."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "privacy_check.py"
HAS_GITLEAKS = shutil.which("gitleaks") is not None or (Path.home() / ".local/bin/gitleaks").exists()


@pytest.mark.skipif(not HAS_GITLEAKS, reason="gitleaks is not installed (the privacy workflow runs the self-test)")
def test_selftest():
    r = subprocess.run([sys.executable, str(SCRIPT), "selftest"], capture_output=True, text=True, check=False)  # noqa: S603
    assert r.returncode == 0, r.stdout + r.stderr


def test_allowed_binaries_exist():
    globs = [g.strip() for g in (ROOT / ".privacy-binaries").read_text().splitlines()
             if g.strip() and not g.startswith("#")]
    assert globs
    for g in globs:
        assert list(ROOT.glob(g)), f"{g} in .privacy-binaries matches no file"
