import subprocess

import pytest
from utils import rawfile
from utils.errors import LoopDeviceAttachError

EINVAL_STDERR = b"losetup: failed to set up loop device: Invalid argument"


@pytest.fixture
def losetup(monkeypatch):
    """Fakes losetup: direct-io attaches fail with `dio_error` (unless None), plain
    ones succeed."""
    state = {"commands": [], "attached": {}, "dio_error": EINVAL_STDERR}
    monkeypatch.setattr(rawfile, "_no_direct_io", set())

    def fake_run(cmd, **_):
        state["commands"].append(cmd)
        if cmd == "losetup -f":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"/dev/loop0\n")
        if cmd.startswith("LC_ALL=C losetup --direct-io=on") and state["dio_error"]:
            raise subprocess.CalledProcessError(1, cmd, stderr=state["dio_error"])
        if "losetup " in cmd and " -f " in cmd:
            file = cmd.rsplit(" -f ", 1)[-1]
            state["attached"][file] = f"/dev/loop{len(state['attached'])}"
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    def fake_attached_loops(file):
        return [state["attached"][file]] if file in state["attached"] else []

    monkeypatch.setattr(rawfile, "run", fake_run)
    monkeypatch.setattr(rawfile, "attached_loops", fake_attached_loops)
    return state


def _disk(tmp_path, name):
    disk = tmp_path / name / "disk.img"
    disk.parent.mkdir()
    disk.touch()
    return str(disk)


def _direct_io_attempts(losetup):
    return [c for c in losetup["commands"] if "--direct-io=on" in c]


def test_attach_loop_falls_back_when_direct_io_is_unsupported(losetup, tmp_path):
    disk = _disk(tmp_path, "vol-1")

    assert rawfile.attach_loop(disk) == "/dev/loop0"
    assert losetup["commands"].index(
        f"LC_ALL=C losetup --direct-io=on -f {disk}"
    ) < losetup["commands"].index(f"losetup -f {disk}")


def test_attach_loop_skips_direct_io_on_a_known_unsupported_filesystem(
    losetup, tmp_path
):
    rawfile.attach_loop(_disk(tmp_path, "vol-1"))
    rawfile.attach_loop(_disk(tmp_path, "vol-2"))

    assert len(_direct_io_attempts(losetup)) == 1
    assert len(losetup["attached"]) == 2


def test_attach_loop_does_not_fall_back_on_other_losetup_errors(losetup, tmp_path):
    losetup["dio_error"] = b"losetup: other failure"
    disk = _disk(tmp_path, "vol-1")

    with pytest.raises(LoopDeviceAttachError):
        rawfile.attach_loop(disk)

    assert f"losetup -f {disk}" not in losetup["commands"]


@pytest.mark.parametrize(
    "block_size,options",
    [(None, ""), (512, "--sector-size 512 "), (4096, "--sector-size 4096 ")],
)
def test_attach_loop_with_block_size(losetup, tmp_path, block_size, options):
    losetup["dio_error"] = None
    disk = _disk(tmp_path, "vol-1")

    assert rawfile.attach_loop(disk, block_size=block_size) == "/dev/loop0"
    assert _direct_io_attempts(losetup) == [
        f"LC_ALL=C losetup --direct-io=on {options}-f {disk}"
    ]


def test_attach_loop_falls_back_with_the_same_block_size(losetup, tmp_path):
    # The volume's filesystem may not mount with another block size
    disks = [_disk(tmp_path, "vol-1"), _disk(tmp_path, "vol-2")]

    for disk in disks:
        rawfile.attach_loop(disk, block_size=4096)

    assert len(_direct_io_attempts(losetup)) == 1
    for disk in disks:
        assert f"losetup --sector-size 4096 -f {disk}" in losetup["commands"]


def test_attach_loop_tries_direct_io_again_with_another_block_size(losetup, tmp_path):
    # e.g. ZFS takes 4096-byte blocks but not 512-byte ones
    rawfile.attach_loop(_disk(tmp_path, "vol-1"), block_size=512)
    rawfile.attach_loop(_disk(tmp_path, "vol-2"), block_size=512)
    losetup["dio_error"] = None
    disk = _disk(tmp_path, "vol-3")

    rawfile.attach_loop(disk, block_size=4096)

    assert len(_direct_io_attempts(losetup)) == 2
    assert _direct_io_attempts(losetup)[-1] == (
        f"LC_ALL=C losetup --direct-io=on --sector-size 4096 -f {disk}"
    )


def test_attach_loop_already_attached(losetup, tmp_path):
    losetup["dio_error"] = None
    disk = _disk(tmp_path, "vol-1")
    rawfile.attach_loop(disk, block_size=4096)

    assert rawfile.attach_loop(disk, block_size=4096) == "/dev/loop0"
    assert len(_direct_io_attempts(losetup)) == 1
