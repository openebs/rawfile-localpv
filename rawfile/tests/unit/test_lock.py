from types import SimpleNamespace

import pytest
from config import config
from utils.lock import VolLock


@pytest.fixture
def volume_id(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "csi_driver", SimpleNamespace(metadata_dir=tmp_path))
    (tmp_path / "pvc-1").mkdir()
    return "pvc-1"


def test_lock_is_exclusive(volume_id):
    with VolLock(volume_id), pytest.raises(BlockingIOError), VolLock(volume_id):
        pass

    with VolLock(volume_id):
        pass


def test_lock_opened_before_release_is_exclusive(volume_id):
    with VolLock(volume_id):
        # Another request that opened the lock file, but didn't lock it yet
        pending = VolLock(volume_id)

    with pending, pytest.raises(BlockingIOError), VolLock(volume_id):
        pass
