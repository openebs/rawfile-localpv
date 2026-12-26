import subprocess

import pytest
from filesystem import utils as fs_utils
from utils import rawfile
from utils.errors import LoopDeviceAttachError, LoopNodeRepairError


class MissingNodePath:
    """Path stand-in for a missing device node."""

    def __init__(self, path):
        self._path = str(path)

    def exists(self):
        return False

    def resolve(self):
        return self

    def as_posix(self):
        return self._path

    def read_text(self):
        raise OSError(f"no sysfs entry for {self._path}")


class SysfsDevPath(MissingNodePath):
    """Path stand-in with a sysfs major:minor."""

    def read_text(self):
        return "7:16\n"


def test_ensure_loop_node_uses_sysfs_major_minor(monkeypatch):
    commands = []
    monkeypatch.setattr(fs_utils, "Path", SysfsDevPath)
    monkeypatch.setattr(
        fs_utils,
        "run",
        lambda cmd, **_: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )

    fs_utils.ensure_loop_node("/dev/loop9999")

    assert commands == ["mknod /dev/loop9999 b 7 16"]


def test_ensure_loop_node_skips_creation_when_sysfs_unreadable(monkeypatch):
    commands = []
    monkeypatch.setattr(fs_utils, "Path", MissingNodePath)
    monkeypatch.setattr(
        fs_utils,
        "run",
        lambda cmd, **_: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )

    # guessing the minor risks mknod'ing the wrong device, e.g. a partition
    # device when loop.max_part > 0
    assert fs_utils.ensure_loop_node("/dev/loop9999") is False
    assert commands == []


def test_ensure_loop_node_is_noop_when_node_exists(monkeypatch):
    commands = []

    class ExistingNodePath(MissingNodePath):
        def exists(self):
            return True

    monkeypatch.setattr(fs_utils, "Path", ExistingNodePath)
    monkeypatch.setattr(fs_utils, "run", lambda cmd, **_: commands.append(cmd))

    assert fs_utils.ensure_loop_node("/dev/loop45") is True
    assert commands == []


def test_ensure_loop_node_ignores_non_loop_devices(monkeypatch):
    commands = []
    monkeypatch.setattr(fs_utils, "run", lambda cmd, **_: commands.append(cmd))

    assert fs_utils.ensure_loop_node("/dev/sda1") is True
    assert commands == []


def test_get_device_for_mountpoint_still_answers_when_node_cannot_be_repaired(
    monkeypatch,
):
    monkeypatch.setattr(fs_utils, "Path", MissingNodePath)
    monkeypatch.setattr(
        fs_utils,
        "run",
        lambda cmd, **_: subprocess.CompletedProcess(
            cmd, 0, stdout=b"/dev/loop9999\n", stderr=b""
        ),
    )

    assert fs_utils.get_device_for_mountpoint("/mnt/vol-1") == "/dev/loop9999"


def test_get_device_for_mountpoint_recreates_missing_loop_node(monkeypatch):
    commands = []

    def fake_run(cmd, **_):
        commands.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 0, stdout=b"/dev/loop9999[/default]\n", stderr=b""
        )

    monkeypatch.setattr(fs_utils, "Path", SysfsDevPath)
    monkeypatch.setattr(fs_utils, "run", fake_run)

    assert fs_utils.get_device_for_mountpoint("/mnt/vol-1") == "/dev/loop9999"
    assert commands[0].startswith("findmnt")
    assert "mknod /dev/loop9999 b 7 16" in commands


def test_attached_loops_recreates_missing_loop_node(monkeypatch):
    backing_file = "/data/vol-1/disk.img"
    backing_by_path = {"/sys/block/loop9999/loop/backing_file": backing_file + "\n"}
    created = []

    class FakeSysPath:
        def __init__(self, path):
            self._path = str(path)

        @property
        def name(self):
            return self._path.rsplit("/", 1)[-1]

        @property
        def parent(self):
            return FakeSysPath(self._path.rsplit("/", 1)[0])

        def as_posix(self):
            return self._path

        def glob(self, pattern):
            assert self._path == "/sys/block" and pattern == "loop*"
            return [FakeSysPath("/sys/block/loop9999")]

        def __truediv__(self, other):
            return FakeSysPath(f"{self._path}/{other}")

        def read_text(self, **_):
            return backing_by_path[self._path]

    monkeypatch.setattr(rawfile, "Path", FakeSysPath)
    monkeypatch.setattr(fs_utils, "Path", SysfsDevPath)
    monkeypatch.setattr(
        fs_utils,
        "run",
        lambda cmd, **_: created.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    monkeypatch.setattr(
        rawfile,
        "run",
        lambda cmd, **_: subprocess.CompletedProcess(
            cmd,
            0,
            stdout=f"/dev/loop9999:0:0:1:0:{backing_file}\n".encode(),
            stderr=b"",
        ),
    )

    assert rawfile.attached_loops(backing_file) == ["/dev/loop9999"]
    assert "mknod /dev/loop9999 b 7 16" in created


def test_attached_loops_raises_when_node_cannot_be_repaired(monkeypatch):
    backing_file = "/data/vol-1/disk.img"
    backing_by_path = {"/sys/block/loop9999/loop/backing_file": backing_file + "\n"}
    losetup_calls = []

    class FakeSysPath:
        def __init__(self, path):
            self._path = str(path)

        @property
        def name(self):
            return self._path.rsplit("/", 1)[-1]

        @property
        def parent(self):
            return FakeSysPath(self._path.rsplit("/", 1)[0])

        def as_posix(self):
            return self._path

        def glob(self, pattern):
            assert self._path == "/sys/block" and pattern == "loop*"
            return [FakeSysPath("/sys/block/loop9999")]

        def __truediv__(self, other):
            return FakeSysPath(f"{self._path}/{other}")

        def read_text(self, **_):
            return backing_by_path[self._path]

    monkeypatch.setattr(rawfile, "Path", FakeSysPath)
    monkeypatch.setattr(fs_utils, "Path", MissingNodePath)
    monkeypatch.setattr(fs_utils, "run", lambda cmd, **_: None)
    monkeypatch.setattr(
        rawfile,
        "run",
        lambda cmd, **_: losetup_calls.append(cmd),
    )

    # losetup -j would silently miss this loop without its node, misreporting
    # an attached device as detached
    with pytest.raises(LoopNodeRepairError):
        rawfile.attached_loops(backing_file)
    assert losetup_calls == []


def test_attach_loop_next_loop_uses_ensure_loop_node(monkeypatch):
    created = []

    def fake_run(cmd, **_):
        if cmd == "losetup -f":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=b"/dev/loop9999\n", stderr=b""
            )
        if cmd.startswith("mknod"):
            created.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(rawfile, "run", fake_run)
    monkeypatch.setattr(fs_utils, "run", fake_run)
    monkeypatch.setattr(fs_utils, "Path", SysfsDevPath)
    monkeypatch.setattr(rawfile, "attached_loops", lambda _: [])
    with pytest.raises(LoopDeviceAttachError):
        rawfile.attach_loop("/data/vol-1/disk.img")

    assert "mknod /dev/loop9999 b 7 16" in created
