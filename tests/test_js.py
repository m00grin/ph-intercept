"""The JavaScript tests in tests/js (the sound chip models and the ships), run with Node's own test runner."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = sorted((Path(__file__).parent / "js").glob("*.mjs"))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node 20 or newer")
@pytest.mark.parametrize("path", JS, ids=lambda p: p.stem)
def test_js(path):
    r = subprocess.run(["node", "--test", "--test-reporter=tap", str(path)], capture_output=True, text=True, timeout=120)
    ran = re.search(r"^# pass (\d+)$", r.stdout, re.M)
    assert r.returncode == 0 and ran and int(ran[1]) > 1, r.stdout[-4000:] + r.stderr[-2000:]
