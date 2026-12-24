# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Migration 0054 gives photos that failed one more try: older versions marked every photo as failed
that was still waiting when the app restarted. And it lets expiry dates last all day. Driven through
the real `alembic upgrade` (subprocess: the migrations package shadows the Alembic library on sys.path
— see test_legal_pages)."""

import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa

from app.models.gallery import Gallery
from app.tasks.image_processing import MAX_PROCESSING_ATTEMPTS


def _row(insp: sa.Inspector, table: str, **given) -> dict[str, object]:
    """Column values for a minimal row: every NOT NULL column without a server default is filled."""
    values: dict[str, object] = {}
    for c in insp.get_columns(table):
        if c["nullable"] or c.get("default") is not None:
            continue
        t = str(c["type"]).upper()
        if "BOOL" in t or "INT" in t:
            values[c["name"]] = 0
        elif "FLOAT" in t or "REAL" in t or "NUMERIC" in t:
            values[c["name"]] = 50.0
        elif "DATE" in t:
            values[c["name"]] = "2026-01-01 00:00:00"
        else:
            values[c["name"]] = "x" + uuid.uuid4().hex[:8]
    return values | given


def test_0054_requeues_failed_photos_once_and_mends_expiry_dates(tmp_path):
    root = Path(__file__).resolve().parents[1]
    alembic_bin = Path(sys.executable).parent / "alembic"
    db_path = tmp_path / "existing.db"
    env = {**os.environ, "DB_URL": f"sqlite:///{db_path}"}

    def alembic(*args: str) -> None:
        r = subprocess.run([str(alembic_bin), *args], cwd=root, env=env, capture_output=True, text=True)
        assert r.returncode == 0, f"alembic {args} failed:\n{r.stderr}"

    alembic("upgrade", "0053")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    insp = sa.inspect(engine)
    with engine.begin() as conn:
        def insert(table: str, **given) -> None:
            row = _row(insp, table, **given)
            names, params = ", ".join(row), ", ".join(f":{k}" for k in row)
            conn.execute(sa.text(f"INSERT INTO {table} ({names}) VALUES ({params})"), row)

        insert("galleries", id="g")
        for image_id, status, deleted_at in (
            ("done", "done", None), ("failed", "error", None), ("failed-deleted", "error", "2026-01-02 00:00:00"),
        ):
            insert("images", id=image_id, gallery_id="g", processing_status=status, deleted_at=deleted_at)
        for gallery_id, expires_at in (
            ("by-old-dialog", "2026-12-31 00:00:00.000000"), ("by-api", "2026-12-31 22:59:59.000000"),
        ):
            insert("galleries", id=gallery_id, expires_at=expires_at)
    engine.dispose()

    alembic("upgrade", "0054")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        rows = conn.execute(sa.text("SELECT id, processing_status, processing_attempts FROM images")).all()
        trashed = conn.execute(sa.text(
            "SELECT count(*) FROM images i, galleries g WHERE i.files_trashed_at IS NOT NULL OR g.files_trashed_at IS NOT NULL"
        )).scalar_one()
        expiry = dict(conn.execute(sa.text("SELECT id, expires_at FROM galleries")).all())
        in_python = conn.execute(sa.select(Gallery.expires_at).where(Gallery.id == "by-old-dialog")).scalar_one()
    engine.dispose()
    assert expiry == {
        "g": None, "by-old-dialog": "2026-12-31 21:59:59.000000", "by-api": "2026-12-31 22:59:59.000000",
    }
    assert in_python == datetime(2026, 12, 31, 21, 59, 59, tzinfo=timezone.utc)
    assert {r[0]: (r[1], r[2]) for r in rows} == {
        "done": ("done", 0),
        "failed": ("pending", MAX_PROCESSING_ATTEMPTS - 1),
        "failed-deleted": ("error", 0),
    }
    assert trashed == 0

    alembic("downgrade", "0053")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    assert "processing_attempts" not in {c["name"] for c in sa.inspect(engine).get_columns("images")}
    engine.dispose()
