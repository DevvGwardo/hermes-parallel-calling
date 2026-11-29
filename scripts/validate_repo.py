#!/usr/bin/env python3
"""Validate repository patch syntax, markdown links, and hygiene."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATCH = ROOT / "parallel-concurrent-turns.patch"


def check_patch(errors: list[str]) -> None:
    if not PATCH.exists():
        errors.append("Missing parallel-concurrent-turns.patch")
        return

    raw = PATCH.read_bytes()
    crlf_count = raw.count(b"\r\n")
    if crlf_count:
        errors.append(f"Patch contains {crlf_count} CRLF line endings; normalize to LF")

    lines = raw.decode("utf-8").splitlines()
    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    i = 0
    while i < len(lines):
        m = hunk_re.match(lines[i])
        if not m:
            i += 1
            continue
        old_expected = int(m.group(2) or 1)
        new_expected = int(m.group(4) or 1)
        j = i + 1
        ctx = add = dele = 0
        while j < len(lines) and not hunk_re.match(lines[j]) and not lines[j].startswith("diff --git "):
            s = lines[j]
            if s == "":
                errors.append(f"Patch line {j + 1}: empty context line inside hunk (must start with ' ')")
                ctx += 1
            elif s.startswith(" "):
                ctx += 1
            elif s.startswith("+"):
                add += 1
            elif s.startswith("-"):
                dele += 1
            j += 1

        if ctx + dele != old_expected or ctx + add != new_expected:
            errors.append(
                f"Patch line {i + 1}: hunk header declares old={old_expected}/new={new_expected}, "
                f"actual old={ctx + dele}/new={ctx + add}"
            )
        i = j

    proc = subprocess.run(
        ["git", "apply", "--stat", str(PATCH)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        errors.append(f"git apply --stat failed: {proc.stderr.strip()}")


def check_links(errors: list[str]) -> None:
    for doc in ROOT.rglob("*.md"):
        text = doc.read_text(encoding="utf-8", errors="replace")
        targets = [m.group(1) for m in re.finditer(r"<img\b[^>]*src=[\"']([^\"']+)", text)]
        targets += [m.group(1).split()[0] for m in re.finditer(r"!?\[[^\]]*\]\(([^)]+)\)", text)]
        for target in targets:
            if target.startswith(("http://", "https://", "#")):
                continue
            if not (doc.parent / target).exists():
                errors.append(f"{doc.name}: broken local link '{target}'")


def check_hygiene(errors: list[str]) -> None:
    for ds in ROOT.rglob(".DS_Store"):
        errors.append(f"Junk file present: {ds.relative_to(ROOT)}")

    proc = subprocess.run(
        ["git", "ls-files", ".DS_Store"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.stdout.strip():
        errors.append(".DS_Store is tracked in git")


def check_upstream_apply(errors: list[str]) -> None:
    checkout = os.getenv("HERMES_UPSTREAM_CHECKOUT")
    if not checkout:
        return
    proc = subprocess.run(
        ["git", "apply", "--check", "--whitespace=error", str(PATCH)],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        errors.append(f"git apply --check failed in {checkout}: {proc.stderr.strip()}")


def main() -> int:
    errors: list[str] = []
    check_patch(errors)
    check_links(errors)
    check_hygiene(errors)
    check_upstream_apply(errors)
    if errors:
        print("VALIDATION FAILED:")
        for err in errors:
            print(f" - {err}")
        return 1
    print("OK: patch format, links, and repository hygiene are clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
