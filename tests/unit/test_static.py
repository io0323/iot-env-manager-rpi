"""同梱した静的ファイル：README の表の版・SHA-256 と一致し、画面は CDN を読まない。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import envmgr.web

WEB = Path(envmgr.web.__file__).parent
VENDOR = WEB / "static" / "vendor"


def test_vendor_files_match_the_readme() -> None:
    rows = re.findall(
        r"^\| `([\w.-]+)` \|.*\| (\d+\.[\d.]+) \| `([0-9a-f]{64})` \|.*?`([\w.-]+)`",
        (VENDOR / "README.md").read_text(),
        re.M,
    )
    assert [r[0] for r in rows] == [
        "htmx.min.js",
        "plotly.min.js",
        "swagger-ui-bundle.js",
        "swagger-ui.css",
    ]
    for name, version, digest, license_ in rows:
        content = (VENDOR / name).read_bytes()
        assert hashlib.sha256(content).hexdigest() == digest
        assert name.endswith(".css") or version.encode() in content
        assert (VENDOR / license_).exists()


def test_pages_load_only_bundled_assets() -> None:
    files = [p for p in WEB.glob("**/*") if p.suffix in (".html", ".css", ".js")]
    files = [p for p in files if VENDOR not in p.parents]
    assert len(files) > 10
    for path in files:
        assert not re.search(r"https?://|src=\"//|href=\"//", path.read_text()), path
