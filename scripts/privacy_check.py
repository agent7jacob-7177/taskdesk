#!/usr/bin/env python3
# ruff: noqa: S603, S607, RUF100 - every subprocess call runs git, tar, gitleaks or this script with fixed arguments
"""Privacy scan for repos that are, or are about to be, public (task 1652, plan #1647).

usage:
  scan_public.py tree REPO [REV]        the tree of REV (default HEAD) exactly as committed
  scan_public.py history REPO           every blob reachable from any ref, plus gitleaks over all history
  scan_public.py range REPO SHA         blobs of SHA that no remote-tracking ref has yet (the pre-push hook)
  scan_public.py text                   the text on standard input (secrets excepted: gitleaks reads trees)
  scan_public.py selftest               plant known strings in a scratch repo and check each is caught
  options: --allow-binary GLOB (repeatable); the scanned tree's .privacy-binaries file adds more globs
           --denylist FILE   the denylist (default: denylist.txt next to this script; missing = error, exit 2)
           --no-denylist     skip the denylist check (the public copy of this script has no denylist)

Checks:
  secret    gitleaks findings (fails closed when gitleaks is missing)
  denylist  the denylist file: names, places, handles, owner and host names. Never allowed:
            rename or remove the text instead
  ip        private IPv4 (10/8, 172.16/12, 192.168/16, 100.64/10)        a line can allow these three with
  home      /home/<user> or /Users/<user> (user and runner are fine)     the marker "privacy: allow"
  email     e-mail addresses (example.com/org/net, the reserved names *.example, *.test, *.invalid and
            *.localhost, noreply GitHub and git@github.com are fine)
  binary    a binary file that no allow glob matches: images and video can hold what a text scan misses
Prints one line per hit as path:line: [check] match, then a summary. Exit 1 on any hit, 0 when clean, 2 on errors.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALLOW_MARK = "privacy: allow"
GENERIC = {
    "ip": re.compile(r"(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
                     r"|192\.168\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})(?![\d.]*\d)"),
    "home": re.compile(r"(?<![\w.])/(?:home|Users)/(?!(?:user|runner)\b)[A-Za-z0-9._-]+"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
}
EMAIL_OK = re.compile(r"(?i)([@.]example\.(?:com|org|net)$|[@.](?:example|test|invalid|localhost)$"
                      r"|noreply\.github\.com$|^git@github\.com$|\.(?:png|jpe?g|gif|svg|webp|css|js)$)")


def load_denylist(path):
    if not path.is_file():
        print(f"scan_public: denylist {path} not found (--no-denylist skips the check)", file=sys.stderr)
        sys.exit(2)
    pats = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        rx = line[3:] if line.startswith("re:") else r"(?<!\w)" + re.escape(line) + r"(?!\w)"
        pats.append((line, re.compile(rx, re.IGNORECASE)))
    if not pats:
        print("scan_public: empty denylist", file=sys.stderr)
        sys.exit(2)
    return pats


def scan_text(path, text, deny, hits):
    for n, line in enumerate(text.splitlines(), 1):
        for _, rx in deny:
            for m in rx.finditer(line):
                hits.append((path, n, "denylist", m.group(0)))
        if ALLOW_MARK in line:
            continue
        for check, rx in GENERIC.items():
            for m in rx.finditer(line):
                if check == "email" and EMAIL_OK.search(m.group(0)):
                    continue
                hits.append((path, n, check, m.group(0)))


def is_binary(data):
    return b"\0" in data[:8000]


def allowed_binary(path, globs):
    return any(fnmatch.fnmatch(path, g) for g in globs)


def git(repo, *args, data=None):
    r = subprocess.run(["git", "-C", repo, *args], input=data, capture_output=True, check=False)
    if r.returncode:
        sys.stderr.write(r.stderr.decode(errors="replace"))
        sys.exit(2)
    return r.stdout


def gitleaks(args, hits, label):
    exe = shutil.which("gitleaks") or str(Path.home() / ".local/bin/gitleaks")
    if not os.access(exe, os.X_OK):
        print("scan_public: gitleaks not found; refusing to call this clean", file=sys.stderr)
        sys.exit(2)
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "r.json"
        r = subprocess.run([exe, *args, "--no-banner", "--redact", "--exit-code", "0", "--report-format", "json",
                            "--report-path", str(rep)], capture_output=True, text=True, check=False)
        if r.returncode or not rep.exists():
            print(f"scan_public: gitleaks failed: {r.stderr[-400:]}", file=sys.stderr)
            sys.exit(2)
        for f in json.loads(rep.read_text() or "[]"):
            hits.append((f.get("File", "?") + (f"@{f['Commit'][:7]}" if f.get("Commit") else ""),
                         f.get("StartLine", 0), "secret", f.get("RuleID", "?")))
    return label


def scan_blobs(repo, rev_args, deny, globs, hits):
    """Scan the blobs `git rev-list --objects rev_args` lists; report each under its first path."""
    paths = {}
    for line in git(repo, "rev-list", "--objects", *rev_args).decode().splitlines():
        sha, _, p = line.partition(" ")
        if p:
            paths.setdefault(sha, p)
    if not paths:
        return 0
    kinds = git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                data="\n".join(paths).encode()).decode().split("\n")
    blobs = [k.split()[0] for k in kinds if k.endswith(" blob")]
    for sha in blobs:
        data = git(repo, "cat-file", "blob", sha)
        p = paths[sha]
        if is_binary(data):
            if not allowed_binary(p, globs):
                hits.append((f"{p}@{sha[:7]}", 0, "binary", f"{len(data)} bytes"))
            continue
        scan_text(f"{p}@{sha[:7]}", data.decode("utf-8", "replace"), deny, hits)
    return len(blobs)


def tree_globs(repo, rev):
    r = subprocess.run(["git", "-C", repo, "show", f"{rev}:.privacy-binaries"],
                       capture_output=True, text=True, check=False)
    if r.returncode:
        return []
    return [g.strip() for g in r.stdout.splitlines() if g.strip() and not g.startswith("#")]


def run(mode, repo, rev, globs, deny):
    hits = []
    repo = str(Path(repo).resolve())
    if mode == "tree":
        rev = rev or "HEAD"
        globs = globs + tree_globs(repo, rev)
        with tempfile.TemporaryDirectory() as td:
            arch = subprocess.Popen(["git", "-C", repo, "archive", rev], stdout=subprocess.PIPE)
            untar = subprocess.Popen(["tar", "-x", "-C", td], stdin=arch.stdout)
            arch.stdout.close()  # only tar holds the pipe now, so git stops if tar stops early
            if untar.wait() or arch.wait():
                print(f"scan_public: cannot read the tree of {rev}", file=sys.stderr)
                sys.exit(2)
            n, root = 0, Path(td).resolve()
            for f in sorted(Path(td).rglob("*")):
                rel = str(f.relative_to(td))
                if f.is_symlink():  # a link is scanned as the text it points to and never followed
                    n += 1
                    scan_text(rel, os.readlink(f), deny, hits)
                    continue
                if not f.is_file() or not f.resolve().is_relative_to(root):
                    continue
                n += 1
                data = f.read_bytes()
                if is_binary(data):
                    if not allowed_binary(rel, globs):
                        hits.append((rel, 0, "binary", f"{len(data)} bytes"))
                    continue
                scan_text(rel, data.decode("utf-8", "replace"), deny, hits)
            gitleaks(["dir", td], hits, "tree")
        what = f"{n} files in {rev}"
    elif mode == "history":
        n = scan_blobs(repo, ["--all"], deny, globs, hits)
        gitleaks(["git", repo, "--log-opts=--all"], hits, "history")
        what = f"{n} blobs on all refs"
    elif mode == "range":
        globs = globs + tree_globs(repo, rev)
        n = scan_blobs(repo, [rev, "--not", "--remotes"], deny, globs, hits)
        gitleaks(["git", repo, f"--log-opts={rev} --not --remotes"], hits, "range")
        what = f"{n} new blobs in {rev[:12]}"
    else:
        sys.exit(2)
    for p, n_, check, m in sorted(set(hits)):
        print(f"{p}:{n_}: [{check}] {m}")
    counts = {}
    for _, _, check, _ in set(hits):
        counts[check] = counts.get(check, 0) + 1
    summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "clean"
    print(f"scan_public {mode}: {what}: {summary}" + ("" if deny else " (denylist off)"))
    return 1 if hits else 0


def run_text(text, deny):
    hits = []
    scan_text("stdin", text, deny, hits)
    for p, n, check, m in sorted(set(hits)):
        print(f"{p}:{n}: [{check}] {m}")
    print(f"scan_public text: {'hits' if hits else 'clean'}" + ("" if deny else " (denylist off)"))
    return 1 if hits else 0


def selftest():
    """Plant known strings in a scratch repo and check each is caught, with and without a denylist."""
    word = "zanzibarquux"
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as dd:
        deny = Path(dd, "denylist.txt")
        deny.write_text(f"# selftest\n{word}\n")

        def sh(*cmd):
            subprocess.run(cmd, cwd=td, check=True, capture_output=True)

        def scan(*extra):
            return subprocess.run([sys.executable, __file__, "tree", td, "--allow-binary", "img/*", *extra],
                                  capture_output=True, text=True, check=False)

        sh("git", "init", "-q")
        sh("git", "config", "user.email", "t@example.com")
        sh("git", "config", "user.name", "t")
        Path(td, "a.txt").write_text(f"hello {word.upper()} there\n")
        Path(td, "b.md").write_text("db at 10.1.2.3 and /home/alice/x and bob@mail.test.org\n")  # privacy: allow
        c_md = (f"10.1.2.3 /home/alice ok ({ALLOW_MARK}); "  # privacy: allow
                "/home/user and git@github.com fine\n"
                "ops@fallback.example, me@host.test and a@b.example.org are reserved names\n")
        Path(td, "c.md").write_text(c_md)
        Path(td, "img").mkdir()
        Path(td, "img/ok.png").write_bytes(b"\x89PNG\0\0data")
        Path(td, "d.png").write_bytes(b"\x89PNG\0\0data")
        os.symlink("/home/alice/notes", Path(td, "lnk"))  # privacy: allow
        sh("git", "add", "-A")
        sh("git", "commit", "-qm", "t")
        out, off = scan("--denylist", str(deny)), scan("--no-denylist")

        def scan_stdin(text):
            return subprocess.run([sys.executable, __file__, "text", "--denylist", str(deny)], input=text,
                                  capture_output=True, text=True, check=False)

        bad = scan_stdin(f"<p>{word}</p>\n<p>10.1.2.3</p>\n")  # privacy: allow
        good = scan_stdin("<p>alpha on omega</p>\n")
    want = ["a.txt:1: [denylist]", "b.md:1: [ip] 10.1.2.3", "b.md:1: [home] /home/alice",  # privacy: allow
            "b.md:1: [email] bob@mail.test.org", "d.png:0: [binary]",  # privacy: allow
            "lnk:1: [home] /home/alice"]  # privacy: allow
    missing = [w for w in want if w not in out.stdout]
    missing += [f"--no-denylist: {w}" for w in want[1:] if w not in off.stdout]
    extra = [line for line in out.stdout.splitlines() if line.startswith(("c.md", "img/"))]
    if "[denylist]" in off.stdout:
        extra.append("--no-denylist still reported a denylist hit")
    missing += [f"text: {w}" for w in ("stdin:1: [denylist]", "stdin:2: [ip] 10.1.2.3")  # privacy: allow
                if w not in bad.stdout]
    if bad.returncode != 1 or good.returncode != 0:
        extra.append(f"text exit codes {bad.returncode}, {good.returncode}")
    ok = out.returncode == 1 and off.returncode == 1 and not missing and not extra
    print("selftest", "ok" if ok else f"FAILED missing={missing} extra={extra}\n{out.stdout}{out.stderr}")
    return 0 if ok else 1


def main(argv):
    globs, rest, deny_path, use_deny = [], [], HERE / "denylist.txt", True
    it = iter(argv)
    for a in it:
        if a == "--allow-binary":
            globs.append(next(it, ""))
        elif a == "--denylist":
            deny_path = Path(next(it, ""))
        elif a == "--no-denylist":
            use_deny = False
        else:
            rest.append(a)
    if rest[:1] == ["selftest"]:
        return selftest()
    if rest == ["text"]:
        return run_text(sys.stdin.read(), load_denylist(deny_path) if use_deny else [])
    if len(rest) < 2 or rest[0] not in ("tree", "history", "range") or (rest[0] == "range" and len(rest) < 3):
        print(__doc__, file=sys.stderr)
        return 2
    deny = load_denylist(deny_path) if use_deny else []
    return run(rest[0], rest[1], rest[2] if len(rest) > 2 else None, globs, deny)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
