"""Prints the changelog section of a release. Its page on GitHub and the app show it before an update."""

import re
import sys
from pathlib import Path


def notes(changelog, tag):
    heading = rf"^## \[{re.escape(tag.removeprefix('v'))}\][^\n]*\n(.*?)(?=^## |\Z)"
    found = re.search(heading, changelog, re.M | re.S)
    if not found or not found[1].strip():
        raise SystemExit(f"CHANGELOG.md has no section for {tag}")
    return found[1].strip()


if __name__ == "__main__":
    print(notes(Path("CHANGELOG.md").read_text(encoding="utf-8"), sys.argv[1]))
