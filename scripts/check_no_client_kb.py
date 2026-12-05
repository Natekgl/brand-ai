#!/usr/bin/env python3
"""Refuse to commit client knowledge-base content or credentials.

  python3 scripts/check_no_client_kb.py            # every tracked file (CI)
  python3 scripts/check_no_client_kb.py --staged   # files staged for commit (pre-commit hook)

Fails when:
  * a file under kb/ or reports/ is tracked (client snapshots and live-run reports live there, git-ignored);
  * a Notion snapshot (JSON with "root_id" and "pages") is anything other than an approved demo fixture:
    it must sit in tests/fixtures/, carry "demo_fixture": true, and have a root id listed in DEMO_ROOT_IDS;
  * a file contains something that looks like a credential (Anthropic/Notion key, JWT, password in a DSN).
"""
import json
import re
import subprocess
import sys

DEMO_ROOT_IDS = {"41f9fe77-490a-800f-8683-de069cc9273b"}   # "AI Revenue Agent — Demo Knowledge Base" (fictional)
BLOCKED_DIRS = ("kb/", "reports/")
SECRET_PATTERNS = {
    "Anthropic API key": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "Notion token": re.compile(r"\b(?:secret|ntn)_[A-Za-z0-9]{30,}"),
    "JWT (e.g. Supabase anon/service_role key)": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "password in a connection string": re.compile(r"postgres(?:ql)?://[^:/\s]+:[^@\s{}]+@"),
    "password= in a DSN": re.compile(r"\bpassword=(?!\{|\$|<)[^\s'\"]{4,}"),
}


def files(staged: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["git", "ls-files"]
    return [f for f in subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.splitlines() if f]


def content(path: str, staged: bool) -> str | None:
    try:
        if staged:
            raw = subprocess.run(["git", "show", f":{path}"], capture_output=True, check=True).stdout
        else:
            raw = open(path, "rb").read()
        return raw.decode("utf-8")
    except (UnicodeDecodeError, FileNotFoundError, subprocess.CalledProcessError):
        return None


def check(path: str, text: str | None) -> list[str]:
    problems = []
    if path.startswith(BLOCKED_DIRS):
        problems.append(f"{path}: files under {' or '.join(BLOCKED_DIRS)} must not be committed")
    if text is None or path == "scripts/check_no_client_kb.py":
        return problems
    if path.endswith(".json") and '"root_id"' in text and '"pages"' in text:
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            d = {}
        if not (path.startswith("tests/fixtures/") and d.get("demo_fixture") is True
                and d.get("root_id") in DEMO_ROOT_IDS):
            problems.append(f"{path}: looks like a Notion KB snapshot that is not an approved demo fixture")
    for name, rx in SECRET_PATTERNS.items():
        if rx.search(text):
            problems.append(f"{path}: contains what looks like a {name}")
    return problems


def main() -> int:
    staged = "--staged" in sys.argv
    problems = [p for f in files(staged) for p in check(f, content(f, staged))]
    for p in problems:
        print(f"BLOCKED: {p}", file=sys.stderr)
    if problems:
        print("Client KB content and credentials stay out of git (see README, 'Confidential data').", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
