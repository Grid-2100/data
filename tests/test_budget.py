"""Exercise budget scans with local directories and an isolated queue."""

import os
import subprocess
from types import SimpleNamespace

import pytest

from grid2100_data.state import State
from grid2100_data.storage import BudgetExceeded, StorageUnavailable, reserve_space


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        yield (
            State(tmp_path / "state"),
            SimpleNamespace(
                root=root,
                fd=fd,
                config={"archive": {"budget_bytes": 100_000}},
                check=lambda *, reserve: None,
            ),
        )
    finally:
        os.close(fd)


def test_reservation_survives_other_lane_finishing_during_scan(archive, monkeypatch):
    state, guard = archive
    other = State(state.root)
    with other.db:
        other.db.execute("INSERT INTO reservations VALUES ('cams', 70000)")
    reserves = []
    guard.check = lambda *, reserve: reserves.append(reserve)

    def scan(*args, **kwargs):
        # The scan has already passed the other lane's last output directory.
        with other.db:
            other.db.execute("DELETE FROM reservations WHERE lane='cams'")
        return SimpleNamespace(returncode=0, stdout=b"20000\t.\n")

    monkeypatch.setattr(subprocess, "run", scan)
    with pytest.raises(BudgetExceeded, match="budget"):
        reserve_space(state, guard, "era5", 20_000)
    assert set(reserves) == {90_000}
    assert not state.db.execute("SELECT * FROM reservations").fetchall()


def test_rename_race_retries_only_the_failed_measure(archive, monkeypatch):
    state, guard = archive
    scans = []

    def scan(cmd, **kwargs):
        scans.append(cmd[2])
        if len(scans) == 2:
            return SimpleNamespace(returncode=1, stdout=b"9000\t.\n")
        return SimpleNamespace(returncode=0, stdout=b"100\t.\n" if len(scans) == 1 else b"500\t.\n")

    monkeypatch.setattr(subprocess, "run", scan)
    assert reserve_space(state, guard, "era5", 20_000) == 500
    assert scans == ["--bytes", "--block-size=1", "--block-size=1"]
    assert state.db.execute("SELECT bytes FROM reservations").fetchone()[0] == 20_000


@pytest.mark.parametrize("lost_mount", [True, False])
def test_failed_scans_never_reserve_or_ignore_guard(archive, monkeypatch, lost_mount):
    state, guard = archive
    attempts = 0

    def scan(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return SimpleNamespace(returncode=1, stdout=b"1\t.\n")

    def check(*, reserve):
        if lost_mount and attempts:
            raise StorageUnavailable("mount changed")

    guard.check = check
    monkeypatch.setattr(subprocess, "run", scan)
    with pytest.raises(StorageUnavailable, match="mount changed" if lost_mount else "measure"):
        reserve_space(state, guard, "cams", 20_000)
    assert attempts == (1 if lost_mount else 3)
    assert not state.db.execute("SELECT * FROM reservations").fetchall()


def test_scan_stays_on_verified_inode_during_temporary_path_swap(archive, monkeypatch):
    state, guard = archive
    (guard.root / "staging").write_bytes(b"x" * 95_000)
    detached = guard.root.with_name("detached")
    run = subprocess.run

    def swap_during_scan(*args, **kwargs):
        guard.root.rename(detached)
        guard.root.mkdir()
        try:
            return run(*args, **kwargs)
        finally:
            guard.root.rmdir()
            detached.rename(guard.root)

    monkeypatch.setattr(subprocess, "run", swap_during_scan)
    with pytest.raises(BudgetExceeded, match="budget"):
        reserve_space(state, guard, "cams", 20_000)
