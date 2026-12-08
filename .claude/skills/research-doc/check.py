#!/usr/bin/env python3
"""Check the structure of a research file (see SKILL.md, "Checker"). Stdlib only.

Usage: python3 .claude/skills/research-doc/check.py docs/research/NN-<slug>.md
"""
import re
import sys
from pathlib import Path

REQUIRED = ["Need", "System today", "Summary of the questions", "Target system",
            "Consequences", "Gates before the build", "Sources"]
HISTORY = [r"\bUpdate 20\d\d", r"the user asked", r"first design",
           r"decision \d+ replaces", r"\bADR\b"]


def check(path: Path) -> list[str]:
    text = path.read_text()
    # Ignore code blocks: Mermaid and code can hold anything.
    prose = re.sub(r"```.*?```", "", text, flags=re.S)
    errors = []
    h2 = re.findall(r"^## (.+)$", prose, flags=re.M)
    for name in REQUIRED:
        if not any(h == name or h.startswith(name + ":") for h in h2):
            errors.append(f"missing section: ## {name}")

    sections = re.split(r"^(?=## )", prose, flags=re.M)
    numbers = []
    for sec in sections:
        m = re.match(r"## Question (\d+): ", sec)
        if not m:
            continue
        n = int(m.group(1))
        numbers.append(n)
        if not re.search(r"^### Options\s*\n+\|", sec, flags=re.M):
            errors.append(f"question {n}: no '### Options' table")
        if not re.search(r"^### (Recommended|Decision): ", sec, flags=re.M):
            errors.append(f"question {n}: no '### Recommended:' or '### Decision:'")
    if numbers != list(range(1, len(numbers) + 1)):
        errors.append(f"questions are not numbered 1..n: {numbers}")

    summary = next((s for s in sections if s.startswith("## Summary of the questions")), "")
    rows = [int(r) for r in re.findall(r"^\| (\d+) \|", summary, flags=re.M)]
    if rows != numbers:
        errors.append(f"summary rows {rows} do not match question sections {numbers}")

    for pattern in HISTORY:
        for m in re.finditer(pattern, prose, flags=re.I if pattern.islower() else 0):
            line = prose.count("\n", 0, m.start()) + 1
            errors.append(f"history word '{m.group(0)}' (prose line {line})")

    for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", prose):
        if "://" in target or target.startswith("mailto:"):
            continue
        if not (path.parent / target).exists():
            errors.append(f"broken link: {target}")

    src = next((s for s in sections if s.startswith("## Sources")), "")
    listed = set(re.findall(r"^- \[([A-Z]{1,2}\d+)\]", src, flags=re.M))
    used = set(re.findall(r"\[([A-Z]{1,2}\d+)\]", prose.replace(src, "")))
    for sid in sorted(used - listed):
        errors.append(f"source [{sid}] is not in ## Sources")
    return errors


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip())
        return 2
    path = Path(sys.argv[1])
    errors = check(path)
    for e in errors:
        print(f"FAIL {path}: {e}")
    if not errors:
        print(f"OK {path}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
