import os
import re
import stat
import subprocess
from pathlib import Path

from utils.commands import run
from utils.errors import InconsistentReadError
from utils.logs import logger

MOUNTINFO = "/proc/self/mountinfo"
MOUNTINFO_MAX_READS = 10


def ensure_loop_node(device: str) -> bool:
    """Create /dev/loopN if missing, e.g. in a static /dev.

    Returns False if the node could not be created or confirmed, e.g. because
    its major:minor could not be determined.
    """
    match = re.fullmatch(r"/dev/loop(\d+)", device)
    if match is None or Path(device).exists():
        return True
    number = match.group(1)
    try:
        # the name only matches the minor when loop.max_part=0
        major, minor = (
            Path(f"/sys/block/loop{number}/dev").read_text().strip().split(":")
        )
    except OSError:
        # guessing major:minor risks mknod'ing the wrong device (e.g. a
        # partition device when loop.max_part > 0)
        logger.warning("No sysfs entry for loop device", device=device)
        return False
    try:
        run(f"mknod {device} b {major} {minor}")
    except subprocess.CalledProcessError:
        # a concurrent caller may have created it
        if not Path(device).exists():
            logger.warning("Could not create loop device node", device=device)
            return False
    return True


def get_device_fs(device: str) -> str | None:
    # Bypass blkid's cache (-c /dev/null): it trusts an entry for 2s after probing a
    # device, so a loop device re-attached to another volume's image right after an
    # unstage would still report the filesystem of the previous one.
    res = run(
        f"blkid -c /dev/null -o value -s TYPE {device}",
        capture_output=True,
        check=False,
    )
    if res.returncode == 2:  # specified token was not found
        return None

    return res.stdout.decode().strip()


def get_device_for_mountpoint(mountpoint: str) -> str | None:
    try:
        output = run(
            f"findmnt -no SOURCE --mountpoint {mountpoint}",
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError:
        return None
    source = output.stdout.decode().strip()
    if not source:
        return None
    # Strip bind-mount subpath notation, "/dev/loop1[/default]" -> "/dev/loop1"
    device = re.sub(r"\[.*\]$", "", source)
    device = Path(device).resolve().as_posix()
    ensure_loop_node(device)
    return device


def _unescape_mountinfo(field: str) -> str:
    # mountinfo escapes space, tab, newline and backslash in octal, e.g. "\040"
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def _read_mountinfo() -> list[str]:
    # Before Linux 5.8, mounts can be missing from mountinfo if others are unmounted
    # while it's read. Like k8s.io/mount-utils, read until two reads in a row match.
    previous = None
    for _ in range(MOUNTINFO_MAX_READS):
        with open(MOUNTINFO) as mountinfo:
            lines = mountinfo.readlines()
        if lines == previous:
            return lines
        previous = lines
    raise InconsistentReadError(MOUNTINFO, MOUNTINFO_MAX_READS)


def _is_device_node(path: str, rdev: int) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    return stat.S_ISBLK(st.st_mode) and st.st_rdev == rdev


def get_mountpoints_for_device(device: str) -> list[str]:
    """
    List where `device` is mounted: the mounts of the filesystem on it, and the
    bind mounts of the device node itself, which is how block volumes are
    published.
    """
    device_path = Path(device).resolve()
    rdev = device_path.stat().st_rdev
    mountpoints = []
    for line in _read_mountinfo():
        # <id> <parent> <major:minor> <root> <mountpoint> <options>
        # [<optional fields>...] - <fstype> <source> <super options>
        fields = line.split()
        separator = fields.index("-", 6)
        root = _unescape_mountinfo(fields[3])
        mountpoint = _unescape_mountinfo(fields[4])
        source = _unescape_mountinfo(fields[separator + 2])
        filesystem_mount = source == device_path.as_posix()
        # A bind mount of the device node has the node's path in /dev as root
        device_node_bind = Path(root).name == device_path.name and (
            _is_device_node(mountpoint, rdev)
        )
        if filesystem_mount or device_node_bind:
            mountpoints.append(mountpoint)
    return mountpoints
