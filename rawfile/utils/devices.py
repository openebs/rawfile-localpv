import ctypes
import errno
import json
import os
import subprocess
from pathlib import Path

from utils.commands import run

SYS_DEV_BLOCK = Path("/sys/dev/block")

STATX_DIOALIGN = 0x2000
_AT_FDCWD = -100


class _StatxTimestamp(ctypes.Structure):
    _fields_ = (
        ("tv_sec", ctypes.c_int64),
        ("tv_nsec", ctypes.c_uint32),
        ("__reserved", ctypes.c_int32),
    )


class Statx(ctypes.Structure):
    """struct statx of <linux/stat.h>"""

    _fields_ = (
        ("stx_mask", ctypes.c_uint32),
        ("stx_blksize", ctypes.c_uint32),
        ("stx_attributes", ctypes.c_uint64),
        ("stx_nlink", ctypes.c_uint32),
        ("stx_uid", ctypes.c_uint32),
        ("stx_gid", ctypes.c_uint32),
        ("stx_mode", ctypes.c_uint16),
        ("__spare0", ctypes.c_uint16),
        ("stx_ino", ctypes.c_uint64),
        ("stx_size", ctypes.c_uint64),
        ("stx_blocks", ctypes.c_uint64),
        ("stx_attributes_mask", ctypes.c_uint64),
        ("stx_atime", _StatxTimestamp),
        ("stx_btime", _StatxTimestamp),
        ("stx_ctime", _StatxTimestamp),
        ("stx_mtime", _StatxTimestamp),
        ("stx_rdev_major", ctypes.c_uint32),
        ("stx_rdev_minor", ctypes.c_uint32),
        ("stx_dev_major", ctypes.c_uint32),
        ("stx_dev_minor", ctypes.c_uint32),
        ("stx_mnt_id", ctypes.c_uint64),
        ("stx_dio_mem_align", ctypes.c_uint32),
        ("stx_dio_offset_align", ctypes.c_uint32),
        # The newer fields, up to the 256 bytes the kernel fills
        ("__spare", ctypes.c_uint64 * 12),
    )


def statx(path, mask: int) -> Statx:
    """statx(2), which os only has from Python 3.15"""
    try:
        libc_statx = ctypes.CDLL(None, use_errno=True).statx
    except AttributeError:
        raise OSError(errno.ENOSYS, "libc has no statx", str(path)) from None
    buf = Statx()
    if libc_statx(_AT_FDCWD, os.fsencode(path), 0, mask, ctypes.byref(buf)) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(path))
    return buf


def logical_block_size(dev: int) -> int | None:
    """Returns the logical block size of the block device dev, None when dev isn't
    one, like the anonymous devices of ZFS, btrfs or tmpfs."""
    sys_dev = SYS_DEV_BLOCK / f"{os.major(dev)}:{os.minor(dev)}"
    if (sys_dev / "partition").exists():
        # A partition has the queue of its disk
        sys_dev = sys_dev / ".."
    try:
        return int((sys_dev / "queue" / "logical_block_size").read_text())
    except FileNotFoundError:
        return None


def direct_io_alignment(file) -> int | None:
    """Returns the alignment, in bytes, of direct I/O to file, as the loop driver
    works it out: what statx reports (Linux 6.1+, on the filesystems that support
    it), else the logical block size of the device of file's filesystem. None when
    neither is known."""
    try:
        file_statx = statx(file, STATX_DIOALIGN)
    except OSError:
        pass
    else:
        # The alignments are zeroed when file can't do direct I/O
        if file_statx.stx_mask & STATX_DIOALIGN and file_statx.stx_dio_mem_align:
            return file_statx.stx_dio_offset_align
    return logical_block_size(os.stat(file).st_dev)


def statvfs(path):
    fs_stat = os.statvfs(path)

    total = fs_stat.f_frsize * fs_stat.f_blocks
    avail = fs_stat.f_frsize * fs_stat.f_bavail
    # FIXME (pgu, 09.02.2026): this is not necessarily true in the sense that
    # f_bavail shows blocks available to non-privileged users; hence usage will
    # implicitly include all the blocks reserved for priviliged users in the
    # stats
    usage = total - avail

    return {
        "fs_size": total,
        "fs_avail": avail,
        "fs_usage": usage,
        "fs_files": fs_stat.f_files,
        "fs_files_avail": fs_stat.f_favail,
        "fs_id": fs_stat.f_fsid,
    }


def stat(filepath):
    stat = os.stat(filepath)

    return {
        "logical_size": stat.st_size,
        "physical_size": stat.st_blocks * 512,
        "dev": stat.st_dev,
    }


def device_stats(dev):
    output = run(
        f"blockdev --getsize64 {dev}", check=True, capture_output=True
    ).stdout.decode()
    dev_size = int(output)
    return {"dev_size": dev_size}


def device_to_mountpoint(
    device: str, first_only: bool = True
) -> None | str | list[str]:
    try:
        output = run(
            f"findmnt --json {'--first-only' if first_only else ''} {device}",
            check=True,
            capture_output=True,
        ).stdout.decode()
        data = json.loads(output)
        return (
            data["filesystems"][0]["target"]
            if first_only
            else [fs["target"] for fs in data["filesystems"]]
        )
    except subprocess.CalledProcessError:
        return None


def mountpoint_to_dev(mountpoint) -> str | None:
    assert Path(mountpoint).is_dir()
    res = run(
        f"findmnt --json --first-only --nofsroot --mountpoint {mountpoint}",
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    data = json.loads(res.stdout.decode().strip())
    return data["filesystems"][0]["source"]
