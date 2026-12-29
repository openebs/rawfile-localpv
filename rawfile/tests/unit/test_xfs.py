import subprocess
from pathlib import Path

import pytest
from filesystem import xfs
from filesystem.base import FileSystemUnFreezeError
from filesystem.xfs import XFS


@pytest.fixture
def fs(monkeypatch):
    monkeypatch.setattr(Path, "is_block_device", lambda self: True)
    return XFS("/dev/loop9999", "/mnt/xfs")


def fail_with(stderr):
    def run(cmd, **_):
        raise subprocess.CalledProcessError(1, cmd, stderr=stderr)

    return run


def test_unfreeze_failure_is_raised(fs, monkeypatch):
    monkeypatch.setattr(xfs, "run", fail_with(b"No such file or directory"))

    with pytest.raises(FileSystemUnFreezeError, match="No such file or directory"):
        fs.unfreeze()


def test_unfreeze_when_not_frozen_is_noop(fs, monkeypatch):
    monkeypatch.setattr(xfs, "run", fail_with(b"Invalid argument"))

    fs.unfreeze()
