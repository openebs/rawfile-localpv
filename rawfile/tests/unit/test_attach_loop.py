import subprocess

import pytest
from utils import rawfile
from utils.errors import LoopDeviceAttachError

FILE = "/data/vol-1/disk.img"
EINVAL_STDERR = (
    b"losetup: /data/vol-1/disk.img: failed to set up loop device: Invalid argument"
)


def test_attach_loop_falls_back_when_direct_io_is_unsupported(monkeypatch):
    commands = []
    attached = []

    def fake_run(cmd, **_):
        commands.append(cmd)
        if cmd == "losetup -f":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=b"/dev/loop0\n", stderr=b""
            )
        if cmd.startswith("LC_ALL=C losetup --direct-io=on"):
            raise subprocess.CalledProcessError(1, cmd, stderr=EINVAL_STDERR)
        if cmd == f"losetup -f {FILE}":
            attached.append("/dev/loop0")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(rawfile, "run", fake_run)
    monkeypatch.setattr(rawfile, "attached_loops", lambda _: list(attached))

    assert rawfile.attach_loop(FILE) == "/dev/loop0"
    assert commands.index(
        f"LC_ALL=C losetup --direct-io=on -f {FILE}"
    ) < commands.index(f"losetup -f {FILE}")


def test_attach_loop_does_not_fall_back_on_other_losetup_errors(monkeypatch):
    commands = []

    def fake_run(cmd, **_):
        commands.append(cmd)
        if cmd == "losetup -f":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=b"/dev/loop0\n", stderr=b""
            )
        if cmd.startswith("LC_ALL=C losetup --direct-io=on"):
            raise subprocess.CalledProcessError(
                1, cmd, stderr=b"losetup: other failure"
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(rawfile, "run", fake_run)
    monkeypatch.setattr(rawfile, "attached_loops", lambda _: [])

    with pytest.raises(LoopDeviceAttachError):
        rawfile.attach_loop(FILE)

    assert f"losetup -f {FILE}" not in commands
