import subprocess

import pytest
from utils import rawfile
from utils.errors import LoopDeviceAttachError

EINVAL_STDERR = b"losetup: failed to set up loop device: Invalid argument"


@pytest.fixture
def losetup(monkeypatch):
    """Fakes losetup: direct-io attaches fail with `dio_error`, plain ones succeed."""
    state = {"commands": [], "attached": {}, "dio_error": EINVAL_STDERR}
    monkeypatch.setattr(rawfile, "_no_direct_io_devs", set())

    def fake_run(cmd, **_):
        state["commands"].append(cmd)
        if cmd == "losetup -f":
            return subprocess.CompletedProcess(cmd, 0, stdout=b"/dev/loop0\n")
        if cmd.startswith("LC_ALL=C losetup --direct-io=on"):
            raise subprocess.CalledProcessError(1, cmd, stderr=state["dio_error"])
        if cmd.startswith("losetup -f "):
            file = cmd.removeprefix("losetup -f ")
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
