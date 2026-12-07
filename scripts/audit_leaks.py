#!/usr/bin/env python3
"""Zero-tolerance secret, PII, and hardcoded-host leak auditor for public GitHub repos."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from pathlib import Path

SKIP_DIRS = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv"}
)
SKIP_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".woff2", ".pdf"})

FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "personal_email",
        re.compile(r"[A-Za-z0-9._%+-]+@(?:gmail|yahoo|outlook|hotmail)\.(?:com|lt)", re.IGNORECASE),
    ),
    ("hardcoded_home", re.compile(r"/home/[a-z][a-z0-9_-]{2,}/")),
    ("lan_ip", re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")),
    ("wg_private_ip", re.compile(r"\b10\.66\.66\.\d{1,3}\b")),
    ("duckdns_domain", re.compile(r"[a-z0-9-]+\.duckdns\.org", re.IGNORECASE)),
    ("mac_address", re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.IGNORECASE)),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)


def _extra_patterns() -> list[tuple[str, re.Pattern[str]]]:
    raw = os.environ.get("AUDIT_EXTRA_TERMS", "").strip()
    if not raw:
        return []
    return [
        (f"extra:{term}", re.compile(re.escape(term), re.IGNORECASE))
        for term in (t.strip() for t in raw.split(","))
        if term
    ]


def _scan_text(
    rel_label: str, text: str, patterns: list[tuple[str, re.Pattern[str]]]
) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for label, pat in patterns:
            if pat.search(line):
                findings.append(f"{rel_label}:{lineno}: [{label}] {line.strip()[:120]}")
    return findings


def scan_repo(root: Path) -> list[str]:
    """Scan all text files under root and return human-readable violation strings."""
    findings: list[str] = []
    self_path = Path(__file__).resolve()
    patterns = [*FORBIDDEN_PATTERNS, *_extra_patterns()]
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in SKIP_EXTS or path.resolve() == self_path:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        findings.extend(_scan_text(str(path.relative_to(root)), text, patterns))
    return findings


def scan_staged(root: Path) -> list[str]:
    """Scan staged git index blobs under root so pre-commit catches leaks before commit."""
    res = subprocess.run(
        ["git", "-C", str(root), "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return [f"<git>: failed to list staged files (rc={res.returncode})"]
    patterns = [*FORBIDDEN_PATTERNS, *_extra_patterns()]
    self_rel = ""
    with contextlib.suppress(ValueError):
        self_rel = str(Path(__file__).resolve().relative_to(root.resolve()))

    findings: list[str] = []
    for raw_name in res.stdout.split(b"\x00"):
        if not raw_name:
            continue
        rel = raw_name.decode("utf-8", errors="surrogateescape")
        p = Path(rel)
        if any(part in SKIP_DIRS for part in p.parts) or p.suffix.lower() in SKIP_EXTS:
            continue
        if rel == self_rel or rel == "scripts/audit_leaks.py":
            continue
        blob = subprocess.run(
            ["git", "-C", str(root), "show", f":{rel}"],
            capture_output=True,
            check=False,
        )
        if blob.returncode != 0 or b"\x00" in blob.stdout[:8192]:
            continue
        text = blob.stdout.decode("utf-8", errors="ignore")
        findings.extend(_scan_text(rel, text, patterns))
    return findings


def main(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    staged = "--staged" in args
    pos = [a for a in args if a != "--staged"]
    target = Path(pos[0]) if pos else Path.cwd()
    if not target.is_dir():
        sys.stderr.write(f"audit_leaks: directory not found: {target}\n")
        return 2
    hits = scan_staged(target.resolve()) if staged else scan_repo(target.resolve())
    mode_label = "staged index" if staged else str(target)
    if hits:
        sys.stderr.write(f"LEAK AUDIT FAILED ({len(hits)} finding(s)) in {mode_label}:\n")
        for h in hits:
            sys.stderr.write(f"  - {h}\n")
        return 1
    sys.stdout.write(f"LEAK AUDIT PASSED: 0 findings in {mode_label}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
