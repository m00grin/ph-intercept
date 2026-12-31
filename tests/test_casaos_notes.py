"""The CasaOS listing's release notes are generated from CHANGELOG.md, so a changelog edit needs a
fresh `casaos_store.py bump`. GitHub fails on it; this catches it before a push (2026-12-26).
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_casaos_release_notes_match_the_changelog():
    notes = subprocess.run([sys.executable, "-I", ".github/scripts/casaos_store.py", "notes"], cwd=ROOT,
                           capture_output=True, text=True, check=True).stdout.strip()
    assert notes
    assert f"    en_US: {json.dumps(notes, ensure_ascii=False)}\n" in (ROOT / "casaos/docker-compose.yml").read_text(), \
        "run: python3 -I .github/scripts/casaos_store.py bump <version>"
