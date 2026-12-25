"""How long a browser may keep the dashboard's own files. They are the same for everyone and hold no lead, so unlike
every other answer (`no-store`) they may be kept: a free host sends them slowly, and it sent all of them on each visit.

The page names each file with the start of its hash (`app.js?v=1a2b3c4d5e`), so a changed file has a new address and a
kept one never goes stale. The page itself is asked about each time, so a deploy is seen at the next visit."""

import hashlib
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parents[2] / "frontend"
MOUNT = "/dashboard/"
VERSION_LENGTH = 10
KEEP = b"public, max-age=31536000, immutable"
ASK_AGAIN = b"no-cache"  # kept, but asked about each time: a yes costs no download


def file_version(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:VERSION_LENGTH]


# Read once: a deploy starts a new process.
VERSIONS = {
    MOUNT + path.relative_to(DASHBOARD_DIR).as_posix(): file_version(path)
    for path in DASHBOARD_DIR.rglob("*") if path.suffix in {".js", ".css", ".svg", ".woff2"}
}


def cache_rule(path: str, query: bytes, status: int) -> bytes | None:
    """The `Cache-Control` of a dashboard file, None for everything else. The long keep is only for the version this
    process really has: while a deploy switches over, an old file could be asked for by its new name."""
    if status not in (200, 304):
        return None
    if path in (MOUNT, f"{MOUNT}index.html"):
        return ASK_AGAIN
    version = VERSIONS.get(path)
    if version is None:
        return None
    return KEEP if query == f"v={version}".encode() else ASK_AGAIN
