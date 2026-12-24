# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Backup & restore (build runs synchronously under TestClient's background tasks).

The suite's DB is built with ``create_all`` (no alembic stamp), so backups taken
without stamping carry ``alembic_revision = None`` and are correctly refused on
restore. Tests that exercise a successful restore stamp the revision first and
no-op the forward migration (the snapshot is already at head). The full
alembic-bootstrapped roundtrip is covered out-of-band; here we pin the endpoint
surface + guardrails."""

import io
import json
import os
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import maintenance, migrations
from app.backup_format import DB_MEMBER
from app.config import settings as cfg
from app.database import SessionLocal
from app.main import app
from app.models.image import Image
from app.services import restore_service
from .conftest import ADMIN_PASSWORD
from .helpers import files_below, make_gallery, png_bytes, stored_name, upload

BACKUP = "/api/admin/settings/backup"
RESTORE = "/api/admin/settings/restore"


def _upload(admin_client, gallery_id):
    return admin_client.post(
        f"/api/galleries/{gallery_id}/images",
        files=[("files", ("p.png", png_bytes(), "image/png"))],
    )


def _stamp_revision(rev="0040"):
    """Give the create_all test DB an alembic stamp so backups carry a known revision."""
    from app.database import engine

    with engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)")
        c.exec_driver_sql("DELETE FROM alembic_version")
        c.exec_driver_sql(f"INSERT INTO alembic_version VALUES ('{rev}')")


def _build_backup(admin_client, scope="full", include_renditions=True) -> dict:
    job = admin_client.post(BACKUP, json={"scope": scope, "include_renditions": include_renditions})
    assert job.status_code == 202, job.text
    job_id = job.json()["id"]
    status = admin_client.get(f"{BACKUP}/{job_id}").json()
    assert status["status"] == "ready", status
    return status


def _download(admin_client, job_id) -> bytes:
    dl = admin_client.get(f"{BACKUP}/{job_id}/download")
    assert dl.status_code == 200, dl.text
    return dl.content


# --- auth ----------------------------------------------------------------------------------

def test_backup_requires_auth():
    anon = TestClient(app)
    assert anon.post(BACKUP, json={"scope": "full"}).status_code == 401
    assert anon.get(BACKUP).status_code == 401


def test_regenerate_previews_endpoint(admin_client):
    anon = TestClient(app)
    assert anon.post("/api/admin/settings/regenerate-previews").status_code == 401
    r = admin_client.post("/api/admin/settings/regenerate-previews")
    assert r.status_code == 200 and r.json()["ok"] is True


# --- backup build --------------------------------------------------------------------------

def test_full_backup_contains_db_uploads_and_manifest(admin_client):
    _stamp_revision()
    g = make_gallery(admin_client, "Wedding")
    _upload(admin_client, g["id"])

    status = _build_backup(admin_client, "full")
    data = _download(admin_client, status["id"])

    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile("manifest.json").read())

    assert "db.sqlite3" in names
    assert any(n.startswith("uploads/") for n in names)
    assert manifest["scope"] == "full"
    assert manifest["alembic_revision"] == "0040"
    assert manifest["counts"]["galleries"] == 1
    assert manifest["db_sha256"]


def test_metadata_scope_excludes_uploads(admin_client):
    g = make_gallery(admin_client, "G")
    _upload(admin_client, g["id"])

    status = _build_backup(admin_client, "metadata")
    data = _download(admin_client, status["id"])

    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
    assert "db.sqlite3" in names
    assert not any(n.startswith("uploads/") for n in names)


def test_exclude_renditions_drops_thumb_medium(admin_client):
    g = make_gallery(admin_client, "G")
    _upload(admin_client, g["id"])  # processing creates thumb/medium synchronously in tests

    status = _build_backup(admin_client, "full", include_renditions=False)
    data = _download(admin_client, status["id"])
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
    assert any("/original/" in n for n in names)
    # all three derived tiers are excluded (thumb/small/medium), originals kept
    assert not any(f"/{v}/" in n for n in names for v in ("thumb", "small", "medium"))


# --- restore guardrails --------------------------------------------------------------------

def test_restore_wrong_password_rejected(admin_client):
    _stamp_revision()
    g = make_gallery(admin_client, "G")
    status = _build_backup(admin_client, "full")
    archive = _download(admin_client, status["id"])

    r = admin_client.post(
        RESTORE,
        files={"file": ("backup.tar", archive, "application/x-tar")},
        data={"password": "wrong-password"},
    )
    assert r.status_code == 400
    assert r.json().get("code") == "invalid_current_password"


def test_restore_rejects_garbage_archive(admin_client):
    r = admin_client.post(
        RESTORE,
        files={"file": ("backup.tar", b"not a tar at all", "application/x-tar")},
        data={"password": ADMIN_PASSWORD},
    )
    assert r.status_code == 400
    assert r.json().get("code") == "backup_invalid"


def test_restore_refuses_newer_schema(admin_client):
    _stamp_revision()
    g = make_gallery(admin_client, "G")
    status = _build_backup(admin_client, "metadata")
    archive = _download(admin_client, status["id"])

    # Stamp the *snapshot* with a revision this binary doesn't know. The gate reads the revision
    # from the DB file (that's what would be migrated), not from the editable manifest — so the
    # manifest is left claiming the old, known revision to prove it isn't trusted.
    buf_in = io.BytesIO(archive)
    out = io.BytesIO()
    with tarfile.open(fileobj=buf_in) as src, tarfile.open(fileobj=out, mode="w:gz") as dst:
        for member in src.getmembers():
            if member.name == "manifest.json":
                manifest = json.loads(src.extractfile(member).read())
                manifest.pop("db_sha256", None)
                payload = json.dumps(manifest).encode()
                member.size = len(payload)
                dst.addfile(member, io.BytesIO(payload))
            elif member.name == DB_MEMBER:
                fd, snap = tempfile.mkstemp(suffix=".db")
                os.write(fd, src.extractfile(member).read())
                os.close(fd)
                con = sqlite3.connect(snap)
                con.execute("UPDATE alembic_version SET version_num = '9999'")
                con.commit()
                con.close()
                member.size = os.path.getsize(snap)
                with open(snap, "rb") as f:
                    dst.addfile(member, f)
                os.remove(snap)
            else:
                dst.addfile(member, src.extractfile(member))
    out.seek(0)

    r = admin_client.post(
        RESTORE,
        files={"file": ("backup.tar.gz", out.read(), "application/gzip")},
        data={"password": ADMIN_PASSWORD},
    )
    assert r.status_code == 400
    assert r.json().get("code") == "backup_schema_newer"


# --- restore roundtrip ---------------------------------------------------------------------

def test_restore_roundtrip_brings_gallery_back(admin_client, monkeypatch):
    _stamp_revision()
    g = make_gallery(admin_client, "Wedding")
    status = _build_backup(admin_client, "full")
    archive = _download(admin_client, status["id"])

    # Disaster: gallery is gone.
    admin_client.delete(f"/api/galleries/{g['id']}")
    assert admin_client.get(f"/api/galleries/{g['id']}").status_code == 404

    # The snapshot is already at head; skip the real subprocess migration.
    from app import migrations
    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)

    r = admin_client.post(
        RESTORE,
        files={"file": ("backup.tar", archive, "application/x-tar")},
        data={"password": ADMIN_PASSWORD},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True

    # Restore starts a fresh token generation → the pre-restore session is dead; log in again.
    assert admin_client.get(f"/api/galleries/{g['id']}").status_code == 401
    _relogin(admin_client)
    back = admin_client.get(f"/api/galleries/{g['id']}")
    assert back.status_code == 200
    assert back.json()["name"] == "Wedding"


def _relogin(client):
    from .conftest import ADMIN_USERNAME

    r = client.post("/api/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD, "remember": False})
    assert r.status_code == 200, r.text


def test_restore_does_not_revive_revoked_sessions(client, admin_client, monkeypatch):
    """A backup carries the token generation of its moment. Restoring it must not re-validate
    tokens revoked since ("sign out everywhere") — restore starts a fresh, random generation."""
    from fastapi.testclient import TestClient

    from app import migrations
    from app.main import app

    _stamp_revision()
    status = _build_backup(admin_client, "metadata")
    archive = _download(admin_client, status["id"])

    # A second device's session from the backup's generation, then revoked everywhere.
    other = TestClient(app)
    _relogin(other)
    stale_cookie = dict(other.cookies)
    assert admin_client.post("/api/auth/logout-all").status_code in (200, 204)
    _relogin(admin_client)

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = admin_client.post(
        RESTORE,
        files={"file": ("backup.tar", archive, "application/x-tar")},
        data={"password": ADMIN_PASSWORD},
    )
    assert r.status_code == 200, r.text

    revived = TestClient(app)
    revived.cookies.update(stale_cookie)
    assert revived.get("/api/auth/me").status_code == 401


def test_restore_regenerates_missing_previews(admin_client, monkeypatch):
    """A renditions-excluded backup must restore to working previews, not broken thumbs:
    restore regenerates the missing thumb/small/medium from the restored originals."""
    import os
    import tempfile

    from app import migrations
    from app.config import settings as cfg
    from app.services import restore_service

    _stamp_revision()
    g = make_gallery(admin_client, "G")
    _upload(admin_client, g["id"])  # sync processing makes original + thumb/small/medium

    status = _build_backup(admin_client, "full", include_renditions=False)
    archive = _download(admin_client, status["id"])

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    fd, path = tempfile.mkstemp(suffix=".tar")
    os.write(fd, archive)
    os.close(fd)
    # CLI/blocking path → previews regenerated synchronously before returning
    restore_service.restore(path, password=None, verify_admin=False)

    gdir = os.path.join(cfg.upload_dir, g["id"])
    assert os.listdir(os.path.join(gdir, "original")), "originals missing after restore"
    for variant in ("thumb", "medium"):
        vdir = os.path.join(gdir, variant)
        assert os.path.isdir(vdir) and os.listdir(vdir), f"{variant} not regenerated after restore"


# --- edge cases: malformed / hostile archives ----------------------------------------------

def _members(archive: bytes) -> dict[str, bytes]:
    """Extract regular-file members of a tar into {name: bytes}."""
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}


def _make_tar(members: dict[str, bytes], *, gzip: bool = False) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz" if gzip else "w") as tar:
        for name, payload in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(payload)
            tar.addfile(ti, io.BytesIO(payload))
    return out.getvalue()


def _restore_via_api(admin_client, archive: bytes, *, name="backup.tar", ctype="application/x-tar"):
    return admin_client.post(
        RESTORE,
        files={"file": (name, archive, ctype)},
        data={"password": ADMIN_PASSWORD},
    )


def test_restore_rejects_corrupted_db_snapshot(admin_client):
    """The manifest's db_sha256 must catch a tampered/truncated DB snapshot before any swap."""
    _stamp_revision()
    make_gallery(admin_client, "G")
    status = _build_backup(admin_client, "full")
    mem = _members(_download(admin_client, status["id"]))

    mem["db.sqlite3"] = mem["db.sqlite3"] + b"bit-rot"  # bytes change → sha256 mismatch
    r = _restore_via_api(admin_client, _make_tar(mem))
    assert r.status_code == 400
    assert r.json().get("code") == "backup_corrupt"


def test_restore_rejects_archive_without_manifest(admin_client):
    """A structurally valid tar that has no manifest.json is refused, not crashed on."""
    archive = _make_tar({"db.sqlite3": b"SQLite format 3\x00 not really"})
    r = _restore_via_api(admin_client, archive)
    assert r.status_code == 400
    assert r.json().get("code") == "backup_invalid"


def test_restore_rejects_archive_without_db_snapshot(admin_client):
    """A tar carrying only a manifest (no db.sqlite3) is refused."""
    manifest = json.dumps({"format_version": 1, "alembic_revision": "0040"}).encode()
    archive = _make_tar({"manifest.json": manifest})
    r = _restore_via_api(admin_client, archive)
    assert r.status_code == 400
    assert r.json().get("code") == "backup_invalid"


def test_restore_rejects_path_traversal_archive(admin_client):
    """A hostile member escaping the extract dir must not be written to disk (tar 'data' filter)."""
    _stamp_revision()
    make_gallery(admin_client, "G")
    status = _build_backup(admin_client, "full")
    mem = _members(_download(admin_client, status["id"]))
    mem["../escape.txt"] = b"pwned"  # would land in exports_dir, outside the temp extract dir

    sentinel = os.path.join(cfg.exports_dir, "escape.txt")
    if os.path.exists(sentinel):
        os.remove(sentinel)

    r = _restore_via_api(admin_client, _make_tar(mem))
    assert r.status_code == 400
    assert r.json().get("code") == "backup_invalid"
    assert not os.path.exists(sentinel), "path-traversal member escaped the extract dir"


# --- edge cases: reliability of the swap ---------------------------------------------------

def test_restore_rolls_back_db_when_migration_fails(admin_client, monkeypatch):
    """If the forward migration fails mid-restore, the DB is rolled back from .bak and media is
    left untouched — the instance must end up exactly as it was before the restore attempt."""
    _stamp_revision()
    before = make_gallery(admin_client, "Before")
    status = _build_backup(admin_client, "full")
    archive = _download(admin_client, status["id"])

    # Exists only in the live instance, not in the snapshot — proves the DB wasn't swapped.
    after = make_gallery(admin_client, "After")

    def boom():
        raise RuntimeError("migration blew up")

    monkeypatch.setattr(migrations, "upgrade_to_head", boom)

    fd, path = tempfile.mkstemp(suffix=".tar")
    os.write(fd, archive)
    os.close(fd)
    with pytest.raises(RuntimeError):
        restore_service.restore(path, password=None, verify_admin=False)

    # DB rolled back: both galleries (including the post-backup one) are still present.
    assert admin_client.get(f"/api/galleries/{before['id']}").status_code == 200
    assert admin_client.get(f"/api/galleries/{after['id']}").status_code == 200


def test_full_restore_round_trips_original_file_bytes(admin_client, monkeypatch):
    """The whole point of a full backup: an original photo's bytes survive the roundtrip exactly."""
    _stamp_revision()
    g = make_gallery(admin_client, "G")
    payload = png_bytes(color=(7, 77, 177), size=(20, 20))
    up = admin_client.post(
        f"/api/galleries/{g['id']}/images",
        files=[("files", ("u.png", payload, "image/png"))],
    )
    assert up.status_code in (200, 201), up.text

    odir = os.path.join(cfg.upload_dir, g["id"], "original")
    stored = os.listdir(odir)[0]
    with open(os.path.join(odir, stored), "rb") as f:
        before = f.read()

    status = _build_backup(admin_client, "full")
    archive = _download(admin_client, status["id"])

    os.remove(os.path.join(odir, stored))  # disaster: the original is gone

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = _restore_via_api(admin_client, archive)
    assert r.status_code == 200, r.text

    with open(os.path.join(odir, stored), "rb") as f:
        assert f.read() == before, "restored original is not byte-identical"


def test_metadata_restore_preserves_existing_uploads(admin_client, monkeypatch):
    """A metadata-only archive carries no uploads/, so restore must leave on-disk originals
    untouched (only the DB + branding + watermarks are swapped). Also exercises the gzip path."""
    _stamp_revision()
    g = make_gallery(admin_client, "G")
    admin_client.post(
        f"/api/galleries/{g['id']}/images",
        files=[("files", ("u.png", png_bytes(), "image/png"))],
    )
    odir = os.path.join(cfg.upload_dir, g["id"], "original")
    stored = os.listdir(odir)[0]

    status = _build_backup(admin_client, "metadata")  # tar.gz, no uploads/
    archive = _download(admin_client, status["id"])

    admin_client.delete(f"/api/galleries/{g['id']}")  # disaster in the DB only

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = _restore_via_api(admin_client, archive, name="backup.tar.gz", ctype="application/gzip")
    assert r.status_code == 200, r.text
    _relogin(admin_client)  # restore starts a fresh token generation

    # DB row is back, and the metadata restore never wiped the original off disk.
    assert admin_client.get(f"/api/galleries/{g['id']}").status_code == 200
    assert os.path.exists(os.path.join(odir, stored)), "metadata restore wiped existing uploads"


def test_full_restore_replaces_whole_instance(admin_client, monkeypatch):
    """Full restore is a complete replacement: a gallery (and its files) created after the
    backup must be gone afterwards — the uploads dir is cleared and swapped, not merged."""
    _stamp_revision()
    kept = make_gallery(admin_client, "Kept")
    status = _build_backup(admin_client, "full")
    archive = _download(admin_client, status["id"])

    later = make_gallery(admin_client, "Later")
    admin_client.post(
        f"/api/galleries/{later['id']}/images",
        files=[("files", ("u.png", png_bytes(), "image/png"))],
    )
    later_dir = os.path.join(cfg.upload_dir, later["id"])
    assert os.path.isdir(later_dir)

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = _restore_via_api(admin_client, archive)
    assert r.status_code == 200, r.text
    _relogin(admin_client)  # restore starts a fresh token generation

    assert admin_client.get(f"/api/galleries/{kept['id']}").status_code == 200
    assert admin_client.get(f"/api/galleries/{later['id']}").status_code == 404
    assert not os.path.exists(later_dir), "uploads dir was merged, not replaced"


# --- restore quiesces the instance ----------------------------------------------------------

def test_restore_refuses_while_background_work_is_running(admin_client, monkeypatch):
    """SQLite's WAL is bound to the DB by name: swapping the file under a live writer would let
    it append old-layout frames into the new database. A busy instance is refused, not swapped."""
    _stamp_revision()
    status = _build_backup(admin_client, "metadata")
    archive = _download(admin_client, status["id"])
    fd, path = tempfile.mkstemp(suffix=".tar.gz")
    os.write(fd, archive)
    os.close(fd)
    monkeypatch.setattr(restore_service, "QUIESCE_TIMEOUT_S", 0.2)

    with maintenance.background_work():  # e.g. a rendition job still on the pool
        with pytest.raises(restore_service.CodedHTTPException) as exc:
            restore_service.restore(path, password=None, verify_admin=False)
    assert exc.value.status_code == 409 and exc.value.code == "instance_busy"
    # The flag is lowered again — the instance serves normally.
    assert not maintenance.restore_in_progress.is_set()
    assert admin_client.get("/api/galleries").status_code == 200


def test_requests_get_503_while_restore_swaps_files(admin_client):
    maintenance.restore_in_progress.set()
    try:
        r = admin_client.get("/api/galleries")
        assert r.status_code == 503 and r.json()["code"] == "maintenance"
        assert r.headers["retry-after"]
    finally:
        maintenance.restore_in_progress.clear()


def test_pool_submit_is_refused_during_restore():
    from concurrent.futures import ThreadPoolExecutor
    ran = []
    pool = ThreadPoolExecutor(max_workers=1)
    maintenance.restore_in_progress.set()
    try:
        assert maintenance.submit(pool, ran.append, 1) is False
    finally:
        maintenance.restore_in_progress.clear()
    assert maintenance.submit(pool, ran.append, 2) is True
    pool.shutdown(wait=True)
    assert ran == [2] and maintenance.counts() == (0, 0)


def test_rollback_keeps_writes_committed_after_the_backup(admin_client, monkeypatch):
    """The rollback snapshot must be WAL-aware: a commit that only lives in `-wal` at swap time
    (`After` below) has to survive a failed restore."""
    _stamp_revision()
    status = _build_backup(admin_client, "metadata")
    archive = _download(admin_client, status["id"])
    after = make_gallery(admin_client, "After")

    def boom():
        raise RuntimeError("migration blew up")

    monkeypatch.setattr(migrations, "upgrade_to_head", boom)
    fd, path = tempfile.mkstemp(suffix=".tar.gz")
    os.write(fd, archive)
    os.close(fd)
    with pytest.raises(RuntimeError):
        restore_service.restore(path, password=None, verify_admin=False)
    assert admin_client.get(f"/api/galleries/{after['id']}").json()["name"] == "After"
    live = migrations.sqlite_path()
    assert not os.path.exists(live + ".bak") and not os.path.exists(live + ".restore")


def test_failed_backup_leaves_no_partial_archive(admin_client, monkeypatch):
    """A build that dies mid-tar must not strand a half-written archive that nothing purges."""
    from app.tasks import backup_task

    def boom(_dest):
        raise RuntimeError("snapshot failed")

    monkeypatch.setattr(backup_task, "_vacuum_snapshot", boom)
    job = admin_client.post(BACKUP, json={"scope": "metadata", "include_renditions": False})
    assert job.status_code == 202
    status = admin_client.get(f"{BACKUP}/{job.json()['id']}").json()
    assert status["status"] == "error"
    backups_dir = os.path.join(cfg.exports_dir, "backups")
    leftovers = [n for n in os.listdir(backups_dir) if job.json()["id"][:8] in n] if os.path.isdir(backups_dir) else []
    assert leftovers == []


# --- quiescence is exclusive and atomic ----------------------------------------------------------

def test_second_restore_refused_while_one_holds_the_instance():
    """Two restores must never swap the same files at once (nor one lower the flag under the other)."""
    with maintenance.quiesce(0.1) as idle:
        assert idle
        with pytest.raises(maintenance.RestoreAlreadyRunning):
            with maintenance.quiesce(0.1):
                pass
        assert maintenance.restore_in_progress.is_set()
    assert not maintenance.restore_in_progress.is_set()


def test_no_new_work_is_counted_once_quiesced():
    """Check-and-count is one step under the lock: once the flag is up nothing new gets counted."""
    with maintenance.quiesce(0.1):
        with pytest.raises(maintenance.RestoreInProgress):
            with maintenance.request_session():
                pass
        with pytest.raises(maintenance.RestoreInProgress):
            with maintenance.background_work():
                pass
        assert maintenance.counts() == (0, 0)


def test_preview_sync_thread_is_counted(monkeypatch):
    """The startup/settings preview sync touches DB + media — a restore must wait for it."""
    import threading

    from app.tasks import preview_upgrade

    started, release = threading.Event(), threading.Event()

    def slow():
        started.set()
        release.wait(5)

    monkeypatch.setattr(preview_upgrade, "_sync_previews", slow)
    preview_upgrade.upgrade_previews_async()
    assert started.wait(5)
    try:
        assert maintenance.counts()[1] == 1
    finally:
        release.set()


def test_backup_includes_media_written_during_the_media_walk(admin_client, monkeypatch):
    """Media is archived before the DB snapshot — but a photo committed while the walk ran (after
    its dir was passed) is in the snapshot. The post-snapshot sweep must pick its file up, or the
    restore has a row with no original."""
    from app.tasks import backup_task

    g = make_gallery(admin_client, "Late")
    late_dir = os.path.join(cfg.upload_dir, g["id"], "original")
    real_snapshot = backup_task._vacuum_snapshot

    def snapshot_after_a_late_upload(dest):
        os.makedirs(late_dir, exist_ok=True)
        with open(os.path.join(late_dir, "late.jpg"), "wb") as f:
            f.write(b"late bytes")
        real_snapshot(dest)

    monkeypatch.setattr(backup_task, "_vacuum_snapshot", snapshot_after_a_late_upload)
    status = _build_backup(admin_client, "full")
    with tarfile.open(fileobj=io.BytesIO(_download(admin_client, status["id"]))) as tar:
        names = tar.getnames()
    assert f"uploads/{g['id']}/original/late.jpg" in names
    assert len(names) == len(set(names)), "a file must not be archived twice"


# --- deletions around backup and restore ---------------------------------------------------------

def test_photo_deleted_while_the_backup_runs_does_not_fail_it(admin_client, monkeypatch):
    """A big library takes hours to pack. One vanished file used to throw all of it away."""
    from app.tasks import backup_task

    g = make_gallery(admin_client, "G")
    kept, gone = upload(admin_client, g["id"], "kept.png"), upload(admin_client, g["id"], "gone.png")
    real_add = backup_task._add_file
    deleted = []

    def delete_first(tar, path, member):
        if not deleted:  # after the folder was listed, before any of its files is opened
            deleted.append(gone)
            admin_client.delete(f"/api/images/{gone}")
        return real_add(tar, path, member)

    monkeypatch.setattr(backup_task, "_add_file", delete_first)
    status = _build_backup(admin_client, "full")
    members = _members(_download(admin_client, status["id"]))
    assert f"uploads/{g['id']}/original/{stored_name(kept)}" in members
    assert not any(stored_name(gone) in name for name in members)


def test_backup_leaves_out_trash_and_temp_files(admin_client):
    g = make_gallery(admin_client, "G")
    admin_client.delete(f"/api/images/{upload(admin_client, g['id'])}")
    half_written = os.path.join(cfg.upload_dir, g["id"], "original", "x.jpg.tmp")
    open(half_written, "wb").close()
    status = _build_backup(admin_client, "full")
    with tarfile.open(fileobj=io.BytesIO(_download(admin_client, status["id"]))) as tar:
        names = tar.getnames()
    assert not any(".trash" in n or n.endswith(".tmp") for n in names)
    # The folders are listed even when empty: restore swaps exactly those it finds.
    assert {"uploads", "branding", "watermarks"} <= set(names)


def test_metadata_restore_brings_back_photos_deleted_since(admin_client, monkeypatch):
    """The rows revive, and their files wait in the trash. Newer deletions must not undo that."""
    _stamp_revision()
    g = make_gallery(admin_client, "G")
    revived, dead = upload(admin_client, g["id"], "revived.png"), upload(admin_client, g["id"], "dead.png")
    admin_client.delete(f"/api/images/{dead}")
    archive = _download(admin_client, _build_backup(admin_client, "metadata")["id"])
    admin_client.delete(f"/api/images/{revived}")
    assert files_below(os.path.join(cfg.upload_dir, g["id"])) == set()

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = _restore_via_api(admin_client, archive, name="backup.tar.gz", ctype="application/gzip")
    assert r.status_code == 200, r.text
    _relogin(admin_client)
    assert [i["id"] for i in admin_client.get(f"/api/galleries/{g['id']}/images").json()] == [revived]
    name = stored_name(revived)
    assert files_below(os.path.join(cfg.upload_dir, g["id"])) == {
        f"{v}/{name}" for v in ("original", "thumb", "small", "medium")
    }


def test_a_stuck_trash_does_not_fail_the_restore(admin_client, monkeypatch):
    """The database has been swapped by then, so an error would only leave everything half done."""
    from app.storage import trash

    _stamp_revision()
    g = make_gallery(admin_client, "G")
    photo = upload(admin_client, g["id"])
    archive = _download(admin_client, _build_backup(admin_client, "metadata")["id"])
    admin_client.delete(f"/api/images/{photo}")

    real_recover, failures = trash.recover, [OSError("Input/output error")]
    monkeypatch.setattr(trash, "recover", lambda *a: _raise(failures.pop()) if failures else real_recover(*a))
    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    r = _restore_via_api(admin_client, archive, name="backup.tar.gz", ctype="application/gzip")
    assert r.status_code == 200, r.text
    assert not failures
    assert len(files_below(os.path.join(cfg.upload_dir, g["id"]))) == 4  # the sweep afterwards made up for it


def _raise(exc: Exception):
    raise exc


def test_restore_finishes_what_the_backup_left_open(admin_client, monkeypatch):
    """A backup taken in the middle of an upload holds photos without previews. One from before the
    trash existed holds deleted photos whose files are in the public folders, and so does one during
    which a photo was deleted: its files were copied already, and the row says they're in the trash."""
    from app.tasks import image_processing

    _stamp_revision()
    g = make_gallery(admin_client, "G")
    waiting, dead, ticked_off = (upload(admin_client, g["id"], f"{n}.png") for n in range(3))
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        db.get(Image, waiting).processing_status = "pending"
        db.get(Image, dead).deleted_at = now
        db.get(Image, ticked_off).deleted_at = db.get(Image, ticked_off).files_trashed_at = now
        db.commit()
    finally:
        db.close()
    archive = _download(admin_client, _build_backup(admin_client, "full")["id"])

    monkeypatch.setattr(migrations, "upgrade_to_head", lambda: None)
    monkeypatch.setattr(image_processing, "submit_image_processing", image_processing.process_image)
    r = _restore_via_api(admin_client, archive)
    assert r.status_code == 200, r.text
    _relogin(admin_client)
    [img] = admin_client.get(f"/api/galleries/{g['id']}/images").json()
    assert img["id"] == waiting and img["processing_status"] == "done"
    assert {os.path.basename(p) for p in files_below(os.path.join(cfg.upload_dir, g["id"]))} == {stored_name(waiting)}
