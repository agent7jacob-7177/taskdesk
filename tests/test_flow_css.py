"""Every class the clock, its wall view and the now view give an element has a CSS rule. An SVG shape whose rule is
gone renders black, and no other test looks at colours: removing two views once took the clock rules along (task 2684)
"""
import re
from pathlib import Path

APP = Path(__file__).parent.parent / "taskdesk"
TEMPLATES = ("_clock_dial.html", "_clock_live.html", "_clock_wall_live.html", "_now_live.html")
STYLES = ("flow.css", "graph.css", "wall.css", "base.css", "components.css")
HOOKS = {"fnow"}  # names the block only, no rule of its own


def _classes(html: str) -> set[str]:
    """The names written out in class attributes; a name built by an expression is left out."""
    html = re.sub(r"\{#.*?#\}", "", html, flags=re.S)
    html = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "\0", html, flags=re.S)
    names = " ".join(re.findall(r'class="([^"]*)"', html)).split()
    return {name.rstrip("\0") for name in names if re.fullmatch(r"[a-z][\w-]*[\w]\0?", name)}


def test_flow_classes_have_rules():
    css = "".join((APP / "static/css" / name).read_text() for name in STYLES)
    styled = set(re.findall(r"\.([a-zA-Z][\w-]*)", re.sub(r"/\*.*?\*/", "", css, flags=re.S)))
    used = set().union(*(_classes((APP / "templates/graph" / name).read_text()) for name in TEMPLATES))
    assert {"fcore", "fdotin", "fhatchline"} <= used  # the patterns above still find them
    assert used - styled == HOOKS
