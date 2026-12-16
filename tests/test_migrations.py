import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_alembic_anchors_relative_database_url_from_a_subdirectory(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "app", project / "app", ignore=ignore)
    shutil.copytree(ROOT / "alembic", project / "alembic", ignore=ignore)
    shutil.copy2(ROOT / "alembic.ini", project / "alembic.ini")

    working = project / "nested"
    working.mkdir()
    env = os.environ.copy()
    env["DATABASE_URL"] = "sqlite+aiosqlite:///./migration%20test.db"
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(project), env.get("PYTHONPATH", "")) if part
    )
    alembic = [
        sys.executable,
        "-B",
        "-m",
        "alembic",
        "-c",
        str(project / "alembic.ini"),
    ]

    online = subprocess.run(
        [*alembic, "upgrade", "head"], cwd=working, env=env, capture_output=True, text=True, timeout=30,
    )
    assert online.returncode == 0, (online.stdout, online.stderr)
    assert (project / "migration test.db").is_file()
    assert not (working / "migration test.db").exists()

    comparison = subprocess.run([*alembic, "check"], cwd=working, env=env, capture_output=True, text=True, timeout=30)
    assert comparison.returncode == 0, (comparison.stdout, comparison.stderr)

    offline = subprocess.run(
        [*alembic, "upgrade", "head", "--sql"], cwd=working, env=env, capture_output=True, text=True, timeout=30,
    )
    assert offline.returncode == 0, (offline.stdout, offline.stderr)

    downgrade = subprocess.run(
        [*alembic, "downgrade", "base"], cwd=working, env=env, capture_output=True, text=True, timeout=30,
    )
    assert downgrade.returncode == 0, (downgrade.stdout, downgrade.stderr)


def test_anchored_url_normalizes_neon_postgres_urls():
    from app.db.session import anchored_url

    neon = "postgresql://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    parsed = anchored_url(neon)
    assert parsed.drivername == "postgresql+asyncpg"
    assert dict(parsed.query) == {"ssl": "require"}

    legacy = "postgres://user:pass@host:5432/mydb?sslmode=require"
    parsed_legacy = anchored_url(legacy)
    assert parsed_legacy.drivername == "postgresql+asyncpg"
    assert dict(parsed_legacy.query) == {"ssl": "require"}

