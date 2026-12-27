import pytest
from utils import rawfile
from utils.rawfile import loop_block_size, round_up_to_block_size


@pytest.mark.parametrize(
    "size,block_size,rounded",
    [
        (5000, None, 5000),
        (4096, 4096, 4096),
        (4097, 4096, 8192),
        (10**9, 4096, 1_000_001_536),
        (10**9 + 1, 512, 1_000_000_512),
    ],
)
def test_round_up_to_block_size(size, block_size, rounded):
    assert round_up_to_block_size(size, block_size) == rounded


@pytest.mark.parametrize(
    "alignment,block_size",
    [
        (None, None),
        (1, 512),
        (512, 512),
        (2048, 2048),
        (4096, 4096),
        # ZFS reports its recordsize, but takes page aligned direct I/O
        (128 * 1024, 4096),
    ],
)
def test_loop_block_size(monkeypatch, alignment, block_size):
    monkeypatch.setattr(rawfile, "direct_io_alignment", lambda _: alignment)

    assert loop_block_size("disk.img") == block_size
