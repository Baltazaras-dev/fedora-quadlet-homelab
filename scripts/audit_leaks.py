#!/usr/bin/env python3
"""Zero-tolerance secret, PII, and hardcoded-host leak auditor for public GitHub repos."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv"})
SKIP_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".woff2", ".pdf"})

FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("personal_email", re.compile(r"[A-Za-z0-9._%+-]+@(?:gmail|yahoo|outlook|hotmail)\.(?:com|lt)", re.IGNORECASE)),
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
        rel = path.relative_to(root)
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pat in patterns:
                if pat.search(line):
                    findings.append(f"{rel}:{lineno}: [{label}] {line.strip()[:120]}")
    return findings


def main(argv: list[str] | None = None) -> int:
    target = Path(argv[0]) if argv else Path.cwd()
    if not target.is_dir():
        sys.stderr.write(f"audit_leaks: directory not found: {target}\n")
        return 2
    hits = scan_repo(target.resolve())
    if hits:
        sys.stderr.write(f"LEAK AUDIT FAILED ({len(hits)} finding(s)) in {target}:\n")
        for h in hits:
            sys.stderr.write(f"  - {h}\n")
        return 1
    sys.stdout.write(f"LEAK AUDIT PASSED: 0 findings in {target}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
