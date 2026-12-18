"""Every calendar text token reads >= 4.5:1 on its surface in both themes (task 1567); table in docs/CALENDAR.md."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("calendar_contrast", ROOT / "scripts/calendar_contrast.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def test_contrast_table_all_pass():
    rows = cc.table()
    assert len(rows) > 30
    low = [(n, round(d, 2), round(light, 2)) for n, _, d, light in rows if min(d, light) < cc.MIN]
    assert not low, low


def test_heat_cap_matches_the_computed_worst_case():
    src = (ROOT / "taskdesk/views/calendar.py").read_text()
    assert re.search(r"round\(20 \* d\[", src)
    assert '"pcs-0", 20,' in (ROOT / "scripts/calendar_contrast.py").read_text()


def test_calendar_css_has_no_hex_and_no_pcs_text():
    css = (ROOT / "taskdesk/static/css/calendar.css").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css)
    # solid --pcs-N hues are fills and borders; text uses the text-safe --pc-N
    assert not re.search(r"(?<![-\w])color:\s*var\(--pcs-", css)
