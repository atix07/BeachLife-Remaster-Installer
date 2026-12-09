"""The Windows window must not import the network code at start: wine.py
(urllib, ssl, tarfile) is a Linux-only import, and net.py (urllib) is loaded
only when the 1.1 patch is actually downloaded (patch_fetch.get).

`lzma` is not on the list: the standard library's own `shutil` imports it
(Python 3.14, checked: `import shutil` alone loads it), and the window cannot
do without shutil. It is not network code."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

CODE = """
import sys
import installer.gui
bad = [m for m in ("urllib.request", "ssl", "http.client", "tarfile",
                    "installer.wine", "installer.net")
       if m in sys.modules]
print(",".join(bad))
"""


@pytest.mark.windows_only
def test_the_windows_window_imports_no_network_code():
    out = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""
