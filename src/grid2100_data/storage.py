"""Mount identity, inode-based write confinement and shared space reservations.

Keep this module standard-library-only: Landlock must be installed before any
native library creates threads. It is inherited by all subsequently created
threads and child processes. No root privileges or system settings are changed.
"""

import ctypes
import fcntl
import json
import os
import platform
import stat
import subprocess
import tomllib
from contextlib import contextmanager
from pathlib import Path


class StorageUnavailable(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


def load_config(path=None):
    path = Path(path or Path.home() / ".config/grid-2100/storage.toml")
    return tomllib.loads(path.read_text())


@contextmanager
def file_lock(path, *, blocking=True):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".new")
    with partial.open("w") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(partial, path)
    fsync_directory(path.parent)


class ArchiveSyncError(OSError):
    """A commit may be visible even though its data failed to reach disk."""


def sync_archive(guard):
    """Require a durable commit even when replaying a previously visible marker."""
    guard.check()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syncfs(guard.fd) != 0:
        error = ctypes.get_errno()
        raise ArchiveSyncError(error, f"Archive syncfs failed: {os.strerror(error)}")
    guard.check()


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def restrict_writes(allowed_directories):
    """Confine writes to already-open directory inodes using Linux Landlock.

    Pass ArchiveGuard.fd for the archive to pin the verified inode even if a
    mount disappears between guard creation and rule installation. Plain paths
    remain supported for the local state directory.

    An underlying mountpoint directory is a different inode from the mounted
    archive root. Even if a mount disappears between checking and an Icechunk
    write, the kernel denies writes to the replacement/root-filesystem path.
    Fail closed when unavailable; no insecure fallback.
    """
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "aarch64"):
        raise StorageUnavailable("Landlock write confinement requires supported Linux")
    if len(os.listdir("/proc/self/task")) != 1:
        raise StorageUnavailable("Write confinement must precede native worker threads")
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(444, 0, 0, 1)
    if abi < 3:
        raise StorageUnavailable("Landlock ABI >= 3 is required; refusing unconfined writes")
    # All mutation rights through ABI 3; reads/network remain unrestricted.
    rights = sum(1 << b for b in [1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])

    class Ruleset(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    attr = Ruleset(rights)
    rule_fd = libc.syscall(444, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if rule_fd < 0:
        raise StorageUnavailable("Cannot create Landlock ruleset")
    opened = []
    try:
        for directory in allowed_directories:
            fd = (
                os.dup(directory)
                if isinstance(directory, int)
                else os.open(directory, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            )
            opened.append(fd)
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise StorageUnavailable("Landlock requires a directory descriptor")
            rule = PathRule(rights, fd)
            if libc.syscall(445, rule_fd, 1, ctypes.byref(rule), 0) != 0:
                raise StorageUnavailable("Cannot add Landlock directory rule")
        if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, rule_fd, 0) != 0:
            raise StorageUnavailable("Cannot enforce Landlock write confinement")
    finally:
        for fd in opened:
            os.close(fd)
        os.close(rule_fd)
    return abi


class ArchiveGuard:
    def __init__(self, config, *, create=False):
        self.config = config
        self.root = Path(config["archive_root"])
        self.mount = Path(config["archive"]["mountpoint"])
        if not self.root.is_absolute() or self.mount not in self.root.parents:
            raise StorageUnavailable("Archive root must be below the configured mount")
        expected_uuid = config["archive"]["expected_filesystem_uuid"]
        result = subprocess.run(
            ["findmnt", "-J", "-M", str(self.mount), "-o", "TARGET,UUID,FSTYPE"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise StorageUnavailable("Archive filesystem is not mounted")
        entries = json.loads(result.stdout).get("filesystems", [])
        if len(entries) != 1 or entries[0].get("uuid") != expected_uuid:
            raise StorageUnavailable("Archive filesystem UUID does not match")
        device = os.stat(Path("/dev/disk/by-uuid") / expected_uuid)
        if not stat.S_ISBLK(device.st_mode):
            raise StorageUnavailable("Expected UUID does not identify a block device")
        mount_fd = os.open(self.mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.device = device.st_rdev
        try:
            if os.fstat(mount_fd).st_dev != self.device:
                raise StorageUnavailable("Mount changed while opening archive")
            fd = os.dup(mount_fd)
            try:
                for component in self.root.relative_to(self.mount).parts:
                    if component in (".", ".."):
                        raise StorageUnavailable("Invalid archive path")
                    if create:
                        try:
                            os.mkdir(component, 0o750, dir_fd=fd)
                        except FileExistsError:
                            pass
                    next_fd = os.open(
                        component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                    )
                    os.close(fd)
                    fd = next_fd
                    if os.fstat(fd).st_dev != self.device:
                        raise StorageUnavailable("Archive path crosses into another filesystem")
                self.fd = fd
                fd = None
            finally:
                if fd is not None:
                    os.close(fd)
        finally:
            os.close(mount_fd)
        try:
            self.inode = os.fstat(self.fd).st_ino
            self.check()
        except Exception:
            self.close()
            raise

    def check(self, *, reserve=0):
        try:
            current = os.stat(self.root)
            mounted = os.stat(self.mount)
            if (current.st_dev, current.st_ino) != (
                self.device,
                self.inode,
            ) or mounted.st_dev != self.device:
                raise StorageUnavailable("Archive mount/root identity changed")
            space = os.fstatvfs(self.fd)
            free = space.f_bavail * space.f_frsize
            if free - reserve < self.config["archive"]["minimum_filesystem_free_bytes"]:
                raise BudgetExceeded("Archive free-space reserve would be crossed")
        except OSError as exc:
            raise StorageUnavailable("Archive filesystem is unavailable") from exc

    def path(self, relative):
        relative = Path(relative)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Expected a safe archive-relative path")
        self.check()
        return self.root / relative

    def close(self):
        os.close(self.fd)


def _measure_archive(guard, measure, reserve):
    # Run du inside the pinned directory. A change to the mount during a
    # scan must not redirect it to the directory underneath the mountpoint.
    fd = getattr(guard, "fd", None)
    directory = f"/proc/self/fd/{fd}" if fd is not None else guard.root
    for _ in range(3):
        guard.check(reserve=reserve)
        try:
            result = subprocess.run(
                ["du", "--summarize", measure, "."],
                cwd=directory,
                pass_fds=(fd,) if fd is not None else (),
                capture_output=True,
                check=False,
            )
        except OSError as exc:
            raise StorageUnavailable("Cannot start archive usage scan") from exc
        guard.check(reserve=reserve)
        # Concurrent atomic renames can make entries disappear between
        # readdir and stat. Never count the partial total printed on error.
        if result.returncode == 0:
            fields = result.stdout.split()
            if fields and fields[0].isdigit():
                return int(fields[0])
            break
    raise StorageUnavailable("Cannot measure archive usage; acquisition paused")


def reserve_space(state, guard, lane, amount):
    """Serialize reservations across workers; count all raw/staging/store bytes."""
    if amount <= 0:
        raise ValueError("A positive space reservation is required")
    with file_lock(state.root / "locks/budget.lock"):
        # Snapshot reservations before scanning. A lane may finish and
        # release its reservation after du has passed its output directory.
        # New reservations cannot start until we release budget.lock.
        other = state.db.execute(
            "SELECT COALESCE(SUM(bytes),0) FROM reservations WHERE lane<>?", (lane,)
        ).fetchone()[0]
        reserved = amount + other
        # --bytes counts sparse staging files in full, but misses the block
        # overhead of small receipts and chunks. Enforce both budget measures.
        used = 0
        for measure in ("--bytes", "--block-size=1"):
            used = max(used, _measure_archive(guard, measure, reserved))
            if used + reserved > guard.config["archive"]["budget_bytes"]:
                raise BudgetExceeded("Project storage budget would be crossed")
        state.db.execute(
            "INSERT OR REPLACE INTO reservations(lane,bytes) VALUES (?,?)", (lane, amount)
        )
        state.db.commit()
        return used
