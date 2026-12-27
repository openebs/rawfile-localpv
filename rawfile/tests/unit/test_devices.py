import ctypes
import errno
import os
import sys

import pytest
from utils import devices
from utils.devices import (
    STATX_DIOALIGN,
    Statx,
    direct_io_alignment,
    logical_block_size,
    statx,
)

STATX_BASIC_STATS = 0x07FF


def test_statx_layout():
    # As in <linux/stat.h>
    assert ctypes.sizeof(Statx) == 256
    assert Statx.stx_mnt_id.offset == 144
    assert Statx.stx_dio_mem_align.offset == 152
    assert Statx.stx_dio_offset_align.offset == 156


@pytest.mark.skipif(sys.platform != "linux", reason="statx is Linux only")
def test_statx(tmp_path):
    file = tmp_path / "disk.img"
    file.write_bytes(b"data")
    file_stat = os.stat(file)

    file_statx = statx(file, STATX_BASIC_STATS)

    assert file_statx.stx_mask & STATX_BASIC_STATS == STATX_BASIC_STATS
    assert file_statx.stx_ino == file_stat.st_ino
    assert file_statx.stx_size == 4
    assert file_statx.stx_mode == file_stat.st_mode
    assert file_statx.stx_mtime.tv_sec == int(file_stat.st_mtime)
    assert (file_statx.stx_dev_major, file_statx.stx_dev_minor) == (
        os.major(file_stat.st_dev),
        os.minor(file_stat.st_dev),
    )


@pytest.mark.skipif(sys.platform != "linux", reason="statx is Linux only")
def test_statx_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        statx(tmp_path / "disk.img", STATX_DIOALIGN)


@pytest.fixture
def sys_dev_block(tmp_path, monkeypatch):
    """A /sys/dev/block with a disk with 4096-byte sectors (8:0) and its partition (8:1)."""
    disk = tmp_path / "devices" / "sda"
    (disk / "queue").mkdir(parents=True)
    (disk / "queue" / "logical_block_size").write_text("4096\n")
    (disk / "sda1").mkdir()
    (disk / "sda1" / "partition").write_text("1\n")
    sys_dev_block = tmp_path / "dev" / "block"
    sys_dev_block.mkdir(parents=True)
    (sys_dev_block / "8:0").symlink_to(disk)
    (sys_dev_block / "8:1").symlink_to(disk / "sda1")
    monkeypatch.setattr(devices, "SYS_DEV_BLOCK", sys_dev_block)


@pytest.mark.parametrize(
    "dev,block_size",
    [
        (os.makedev(8, 0), 4096),
        (os.makedev(8, 1), 4096),
        # The anonymous devices of e.g. ZFS aren't block devices
        (os.makedev(0, 52), None),
    ],
)
def test_logical_block_size(sys_dev_block, dev, block_size):
    assert logical_block_size(dev) == block_size


def fake_statx(monkeypatch, mask=STATX_DIOALIGN, mem_align=4, offset_align=4096):
    def fake(path, request_mask):
        assert request_mask == STATX_DIOALIGN
        return Statx(
            stx_mask=mask,
            stx_dio_mem_align=mem_align,
            stx_dio_offset_align=offset_align,
        )

    monkeypatch.setattr(devices, "statx", fake)
    monkeypatch.setattr(devices, "logical_block_size", lambda _: 512)


def test_direct_io_alignment_from_statx(tmp_path, monkeypatch):
    fake_statx(monkeypatch)

    assert direct_io_alignment(tmp_path) == 4096


@pytest.mark.parametrize(
    "mask,mem_align",
    [
        # Linux before 6.1, or a filesystem which doesn't report it
        (0, 0),
        # A file which can't do direct I/O
        (STATX_DIOALIGN, 0),
    ],
)
def test_direct_io_alignment_without_statx(tmp_path, monkeypatch, mask, mem_align):
    fake_statx(monkeypatch, mask=mask, mem_align=mem_align, offset_align=0)

    assert direct_io_alignment(tmp_path) == 512


def test_direct_io_alignment_when_statx_fails(tmp_path, monkeypatch):
    def fail(path, mask):
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS), str(path))

    monkeypatch.setattr(devices, "statx", fail)
    monkeypatch.setattr(devices, "logical_block_size", lambda _: None)

    assert direct_io_alignment(tmp_path) is None
