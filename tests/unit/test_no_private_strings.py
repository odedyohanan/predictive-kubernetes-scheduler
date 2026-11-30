"""Guard for a public repository: files that git would publish must not contain local usernames,
home-directory paths or personal email addresses.

Patterns are built at runtime so this file itself stays clean."""

import getpass
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ALLOWED_EMAILS = {"noreply@anthropic.com", "yohanan.oded@gmail.com"}


def publishable_files() -> list[Path]:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [REPO / p for p in out.splitlines() if (REPO / p).is_file()]


def patterns() -> dict[str, re.Pattern[str]]:
    home_prefixes = ["/" + "Users" + "/", "/" + "home" + "/"]
    pats = {
        "home path": re.compile("|".join(re.escape(p) + r"[A-Za-z0-9._-]+" for p in home_prefixes)),
        "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    }
    user = getpass.getuser()
    if len(user) >= 3:
        pats["local username"] = re.compile(rf"\b{re.escape(user)}\b")
    return pats


def test_no_private_strings_in_publishable_files():
    pats = patterns()
    problems = []
    for f in publishable_files():
        try:
            text = f.read_text()
        except UnicodeDecodeError:
            continue
        for label, pat in pats.items():
            for m in pat.finditer(text):
                if label == "email" and m.group(0) in ALLOWED_EMAILS:
                    continue
                problems.append(f"{f.relative_to(REPO)}: {label}")
    assert not problems, "private strings found:\n" + "\n".join(sorted(set(problems)))
