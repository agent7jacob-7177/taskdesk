"""The wall screens have their own style sheets (task 2707; docs/PAGES.md "The wall keeps working"): no wall loads a
sheet of the normal pages, every class on a wall has a rule in the wall's own sheets, and every value those sheets read
is their own. A change to tests/e2e/wall_check.py's three pages belongs here too."""
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "taskdesk"
TEMPLATES = APP / "templates"
STATIC = APP / "static"
WALLS = ("live/wall.html", "graph/clock_wall.html")
LANE_STYLES = ("you", "peer", "cli", "cc", "qwen", "sub", "sched")  # entity_flow_lanes_style_check: l-<style>
# Names without a rule of their own on that wall. wstage: wall.js finds the stage by it, live_wall.css styles lw-stage.
# wpick, lw-pick: wall_pick.html is shared and carries both walls' names. fnow: the group of the clock's hand.
HOOKS = {"live/wall.html": {"wstage", "wpick"}, "graph/clock_wall.html": {"lw-pick", "fnow"}}


def _template(name: str) -> str:
    return re.sub(r"\{#.*?#\}", "", (TEMPLATES / name).read_text(), flags=re.S)


def _parts(name: str) -> list[str]:
    """The template and everything it includes."""
    found = [name]
    for included in re.findall(r'\{%-?\s*include\s+"([^"]+\.html)"', _template(name)):
        found += _parts(included)
    return found


def _links(name: str) -> list[str]:
    return [href for part in _parts(name)
            for tag in re.findall(r"<link\b[^>]*>", _template(part)) if 'rel="stylesheet"' in tag
            for href in re.findall(r'href="([^"]+)"', tag)]


def _css(href: str) -> str:
    return re.sub(r"/\*.*?\*/", "", (STATIC / href.removeprefix("/static/")).read_text(), flags=re.S)


def _sheets(wall: str) -> str:
    return "".join(_css(href) for href in _links(wall))


def _classes(html: str) -> set[str]:
    """The names in class attributes, also those an expression picks from quoted strings."""
    names = set()
    for value in re.findall(r'\bclass="([^"]*)"', html):
        expression = r"\{\{.*?\}\}|\{%.*?%\}"
        for code in re.findall(expression, value):
            names |= {word for text in re.findall(r"'([^']*)'", code) for word in text.split()}
        # a name an expression completes ("l-{{ colour }}") is left out: LANE_STYLES has those
        names |= {word for word in re.sub(expression, "\0", value).replace("\0 ", " ").split() if "\0" not in word}
    return names


def test_no_wall_loads_a_sheet_of_the_normal_pages():
    pages = [p.relative_to(TEMPLATES).as_posix() for p in TEMPLATES.rglob("*.html")]
    normal = {href for page in pages if page not in WALLS for href in _links(page)}
    assert {"/static/css/tokens.css", "/static/css/flow.css", "/static/css/base.css"} <= normal
    for wall in WALLS:
        assert _links(wall) and not set(_links(wall)) & normal, wall
        assert "@import" not in _sheets(wall), wall
        assert not any("{% extends" in _template(part) for part in _parts(wall)), wall


@pytest.mark.parametrize("wall", WALLS)
def test_every_class_on_a_wall_has_a_rule_in_its_own_sheets(wall):
    html = "".join(_template(part) for part in _parts(wall))
    used = _classes(html) | set(re.findall(r'"(s-[a-z]+)"', html))
    if wall == "live/wall.html":
        used |= set(re.findall(r'"(s-[a-z]+)\b', (STATIC / "js/live_wall.js").read_text()))  # the cards' states
        assert {"lw-stage", "lw-pick", "s-prog", "s-done"} <= used  # the patterns above still find them
    else:
        used |= {f"l-{style}" for style in LANE_STYLES}
        assert {"wstage", "fcore", "fmajor", "five", "stale"} <= used
    styled = set(re.findall(r"\.([a-zA-Z][\w-]*)", _sheets(wall)))
    assert used - styled == HOOKS[wall], sorted(used - styled)


@pytest.mark.parametrize("wall", WALLS)
def test_a_wall_reads_only_its_own_values(wall):
    css = _sheets(wall)
    assert set(re.findall(r"var\(\s*(--[\w-]+)", css)) <= set(re.findall(r"(--[\w-]+)\s*:", css))
    for href in _links(wall):
        if not href.endswith("/wall_tokens.css"):
            assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", _css(href)), href


def test_wall_themes_are_complete_and_auto_matches_light():
    css = _css("/static/css/wall_tokens.css")

    def values(selector: str) -> dict[str, str]:
        blocks = re.findall(rf"(?<![\w\]\)]){re.escape(selector)}\s*\{{([^}}]*)\}}", css)
        assert blocks, selector
        return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", "".join(blocks)))

    dark, light = values(":root"), values(':root[data-theme="light"]')
    assert light == values(':root:not([data-theme="dark"])')
    assert {name for name, value in dark.items() if value.startswith(("#", "rgb"))} == set(light)
