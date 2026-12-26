"""WCAG contrast of every calendar text token on its surface, both themes (task 1567).

Reads the token values from tokens.css (no colours of its own) and prints the table that sits in docs/CALENDAR.md. 
tests/test_calendar_contrast.py asserts every row is >= 4.5. Run: uv run python scripts/calendar_contrast.py

A colour is a token name ("mut"), or ("mix", token, percent, base) for color-mix(in srgb, var(--token) N%, transparent)
laid over *base* (itself a colour), or ("alpha", token, a, base) for a layer drawn with opacity a.
"""
import re
from pathlib import Path

TOKENS = Path(__file__).resolve().parent.parent / "taskdesk/static/css/tokens.css"
MIN = 4.5


def theme_values(css: str, theme: str) -> dict[str, str]:
    """Token values of a theme: the shared :root block, then the dark block or the light override."""
    blocks = re.findall(r"([^{}]*)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    sel = {"dark": [":root"], "light": [":root", ':root[data-theme="light"]']}[theme]
    vals: dict[str, str] = {}
    for want in sel:
        for head, body in blocks:
            if head.strip() == want:
                vals.update(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})\b", body))
    return vals


def rgb(hexcol: str) -> tuple[float, float, float]:
    return tuple(int(hexcol[i:i + 2], 16) for i in (1, 3, 5))


def solve(c, v: dict[str, str]) -> tuple[float, float, float]:
    if isinstance(c, str):
        return rgb(v["--" + c])
    kind, tok, amt, base = c
    top, under = rgb(v["--" + tok]), solve(base, v)
    a = amt / 100 if kind == "mix" else amt
    return tuple(t * a + u * (1 - a) for t, u in zip(top, under, strict=True))


def lum(c) -> float:
    def f(x):
        x /= 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (f(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b) -> float:
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def heat(base="surf"):
    """The busiest month cell: --pcs-0 at 20 % (views/calendar.py HEAT_MAX) under its content."""
    return ("mix", "pcs-0", 20, base)


def pairs():
    out = []

    def add(name, fg, bg):
        out.append((name, fg, bg))

    for n in ("surf", "surf2"):
        add(f"muted text on {n}", "mut", n)
    add("muted text on busiest month cell", "mut", heat())
    add("text on busiest month cell", "tx", heat())
    add("text on surface", "tx", "surf")
    add("today's day number", "tx", "surf")
    add("today's day number on busiest cell", "tx", heat())
    add("'+N more' link", "tx", "surf")
    add("'+N more' link on busiest cell", "tx", heat())
    add("Month | Week | Day, current", "tx", "surf3")
    add("Show button", "tx", "surf")
    add("Show button, active", "tx", ("mix", "acc", 18, "surf"))
    add("Show menu item", "tx", "surf")
    add("Today strip, muted", "mut", "surf")
    add("Today strip, text", "tx", "surf")
    add("Today strip, link", "acc", "surf")
    add("planned chip", "tx", ("mix", "todo", 15, "surf"))
    add("due chip", "tx", ("mix", "prob", 15, "surf"))
    add("one-off chip", "tx", ("mix", "needs", 15, "surf"))
    add("quota chip", "tx", ("mix", "hold", 15, "surf"))
    add("planned chip on busiest cell", "tx", ("mix", "todo", 15, heat()))
    add("due chip on busiest cell", "tx", ("mix", "prob", 15, heat()))
    add("out-of-month day", "mut", ("mix", "surf", 45, "bg"))
    add("legend on bg", "mut", "bg")
    for i in range(8):
        add(f"timeline bar label, lane colour pcs-{i}", "on-acc", f"pcs-{i}")
    add("now pill", "on-acc", "pcs-6")
    add("marker label (planned, quota)", "tx", "surf")
    add("marker label, due", "pc-6", "surf")
    add("past quota marker label", "mut", "surf")
    add("lane name, sub-line", "mut", "surf")
    add("'+N stacked'", "pc-6", "surf")
    add("axis tick labels", "mut", "surf")
    add("job band (≈ runs/day)", "mut", ("mix", "mut", 22, "surf"))
    add("job band, failed", "pc-6", ("mix", "pcs-6", 12, "surf"))
    add("job chip", "mut", "surf2")
    add("one-off job chip", "pc-4", ("mix", "pcs-4", 16, "surf"))
    add("agenda: due", "pc-6", ("mix", "pcs-6", 12, "surf"))
    add("agenda: due, time", "mut", ("mix", "pcs-6", 12, "surf"))
    add("agenda: one-off", "pc-4", ("mix", "pcs-4", 12, "surf"))
    add("agenda: one-off, time", "mut", ("mix", "pcs-4", 12, "surf"))
    add("agenda: planned", "pc-1", "surf")
    add("agenda: weekly job", "tx", "surf3")
    add("agenda: weekly job, time", "mut", "surf3")
    add("agenda: quota", "mut", "surf3")
    return out


def table() -> list[tuple[str, str, float, float]]:
    css = TOKENS.read_text()
    dark, light = theme_values(css, "dark"), theme_values(css, "light")
    rows = []
    for name, fg, bg in pairs():
        r = [ratio(solve(fg, v), solve(bg, v)) for v in (dark, light)]
        rows.append((name, fg if isinstance(fg, str) else fg[1], r[0], r[1]))
    return rows


if __name__ == "__main__":
    print("| Pair | Text token | Dark | Light |\n| --- | --- | --- | --- |")
    for name, fg, dk, lt in table():
        print(f"| {name} | `--{fg}` | {dk:.1f} | {lt:.1f} |")
    low = [r for r in table() if min(r[2], r[3]) < MIN]
    print(f"\n{len(low)} below {MIN}:", *(r[0] for r in low), sep="\n  ")
