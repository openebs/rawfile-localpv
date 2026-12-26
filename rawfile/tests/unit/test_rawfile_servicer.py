import json
from pathlib import Path
from types import SimpleNamespace

import grpc
import pytest
import rawfile_servicer
from config import config
from csi import csi_pb2
from rawfile_servicer import (
    NODE_NAME_TOPOLOGY_KEY,
    RawFileControllerServicer,
    RawFileNodeServicer,
)
from utils import storage_pool
from utils import volume_manager as volume_manager_module

VOLUME_ID = "pvc-1"
SOURCE_ID = "pvc-source"
SIZE = 60
CLONE = csi_pb2.VolumeContentSource(
    volume=csi_pb2.VolumeContentSource.VolumeSource(volume_id=SOURCE_ID)
)
RESTORE = csi_pb2.VolumeContentSource(
    snapshot=csi_pb2.VolumeContentSource.SnapshotSource(
        snapshot_id=f"{SOURCE_ID}/snap-1"
    )
)


class Aborted(Exception):
    pass


class Context:
    # Like grpc's servicer context: abort() records the status and raises
    def __init__(self):
        self._state = SimpleNamespace(code=None, details=None)

    def abort(self, code, details):
        self._state.code = code
        self._state.details = details.encode()
        raise Aborted(details)


class TaskManager:
    # Keeps the tasks it ran, as if they were still pending
    def __init__(self, on_run=lambda: None):
        self.runs = []
        self._on_run = on_run

    def hash_task_info(self, *args):
        return args

    def get_task(self, task_id):
        return {"state": "Running"} if task_id in self.runs else None

    def run_task(self, *args):
        self.runs.append(args)
        self._on_run()


@pytest.fixture(autouse=True)
def capabilities(monkeypatch):
    monkeypatch.setattr(
        config,
        "csi_driver",
        SimpleNamespace(
            capabilities=SimpleNamespace(
                snapshots=SimpleNamespace(enabled=False),
                resize=SimpleNamespace(enabled=False),
            )
        ),
    )


@pytest.fixture
def meta_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        config,
        "csi_driver",
        SimpleNamespace(
            metadata_dir=tmp_path,
            default_pool="default",
            storage_pools={"default": SimpleNamespace(path=tmp_path)},
            capabilities=SimpleNamespace(snapshots=SimpleNamespace(enabled=True)),
        ),
    )
    monkeypatch.setattr(rawfile_servicer, "send_event", lambda _: None)
    # Fast-forward the wait for the volume to be ready
    clock = iter(range(0, 3600, 10))
    monkeypatch.setattr(
        rawfile_servicer,
        "time",
        SimpleNamespace(time=lambda: next(clock), sleep=lambda _: None),
    )
    path = tmp_path / VOLUME_ID / "disk.meta"
    path.parent.mkdir()
    return path


@pytest.fixture
def capacity(monkeypatch):
    def set_capacity(value):
        monkeypatch.setattr(storage_pool, "get_capacity", lambda _: value)

    return set_capacity


@pytest.fixture
def physical_sizes(monkeypatch):
    """The physical size of the files on disk, by path: the others don't exist."""
    sizes = {}

    def stat(path):
        if Path(path) not in sizes:
            raise FileNotFoundError(path)
        return {"physical_size": sizes[Path(path)]}

    monkeypatch.setattr(volume_manager_module, "stat", stat)
    return sizes


def test_controller_supports_single_node_multi_writer():
    Cap = csi_pb2.ControllerServiceCapability
    servicer = RawFileControllerServicer(task_manager=None)

    response = servicer.ControllerGetCapabilities(
        csi_pb2.ControllerGetCapabilitiesRequest(), None
    )

    assert Cap(rpc=Cap.RPC(type=Cap.RPC.SINGLE_NODE_MULTI_WRITER)) in (
        response.capabilities
    )


def test_node_supports_single_node_multi_writer():
    Cap = csi_pb2.NodeServiceCapability
    servicer = RawFileNodeServicer(node_name="node-1")

    response = servicer.NodeGetCapabilities(csi_pb2.NodeGetCapabilitiesRequest(), None)

    assert Cap(rpc=Cap.RPC(type=Cap.RPC.SINGLE_NODE_MULTI_WRITER)) in (
        response.capabilities
    )


def create_volume(task_manager, source=None):
    request = csi_pb2.CreateVolumeRequest(
        name=VOLUME_ID,
        capacity_range=csi_pb2.CapacityRange(required_bytes=SIZE),
        accessibility_requirements=csi_pb2.TopologyRequirement(
            preferred=[csi_pb2.Topology(segments={NODE_NAME_TOPOLOGY_KEY: "node-1"})]
        ),
        volume_content_source=source,
    )
    context = Context()
    try:
        return RawFileControllerServicer(task_manager).CreateVolume(request, context)
    except Aborted:
        return context._state.code


def write_meta(meta_file, **meta):
    meta_file.write_text(json.dumps({"storage_pool": "default", **meta}))


def test_new_volume_starts_task(meta_file, capacity):
    capacity(SIZE)
    task_manager = TaskManager(on_run=lambda: write_meta(meta_file, ready=True))

    response = create_volume(task_manager)

    assert response.volume.volume_id == VOLUME_ID
    assert len(task_manager.runs) == 1


def test_new_volume_must_fit_in_pool(meta_file, capacity):
    capacity(SIZE - 1)
    task_manager = TaskManager()

    assert create_volume(task_manager) == grpc.StatusCode.RESOURCE_EXHAUSTED
    assert task_manager.runs == []


def test_retry_of_created_volume_ignores_capacity(meta_file, capacity):
    # The volume took the space it was asked for, the response got lost
    capacity(0)
    write_meta(meta_file, ready=True)
    task_manager = TaskManager()

    response = create_volume(task_manager)

    assert response.volume.volume_id == VOLUME_ID
    assert task_manager.runs == []


def test_retry_waits_for_volume_still_being_created(meta_file, capacity):
    # e.g. copying the data without CoW takes longer than a CreateVolume call
    task_manager = TaskManager(on_run=lambda: write_meta(meta_file, ready=False))
    capacity(SIZE)
    assert create_volume(task_manager) == grpc.StatusCode.DEADLINE_EXCEEDED

    # Even if it doesn't fit anymore: the task can't be stopped
    capacity(0)
    assert create_volume(task_manager) == grpc.StatusCode.DEADLINE_EXCEEDED
    assert len(task_manager.runs) == 1
    assert meta_file.exists()


@pytest.mark.parametrize(
    "source, rest",
    [
        # The snapshot isn't the volume's own: only the image counts
        pytest.param(RESTORE, SIZE - 20, id="restore"),
        # The clone also took the space of its source's temporary snapshot
        pytest.param(CLONE, 3 * SIZE - 20 - 30, id="clone"),
    ],
)
def test_retry_of_stopped_volume_only_needs_the_rest(
    meta_file, capacity, physical_sizes, source, rest
):
    # e.g. its task ran out of retries and was dropped
    image = meta_file.parent / "disk.img"
    write_meta(meta_file, ready=False, img_file=image.as_posix())
    image.touch()
    source_meta = meta_file.parent.parent / SOURCE_ID / "disk.meta"
    source_meta.parent.mkdir()
    write_meta(source_meta, ready=True)
    snapshots = source_meta.parent / "snapshots"
    temp_snapshot = snapshots / "temp" / f"{VOLUME_ID}-clone-source.img"
    temp_snapshot.parent.mkdir(parents=True)
    temp_snapshot.touch()
    (snapshots / "snap-1.img").touch()
    physical_sizes[image] = 20
    physical_sizes[temp_snapshot] = 30

    capacity(rest)
    task_manager = TaskManager()
    assert create_volume(task_manager, source) == grpc.StatusCode.DEADLINE_EXCEEDED
    assert len(task_manager.runs) == 1

    capacity(rest - 1)
    task_manager = TaskManager()
    assert create_volume(task_manager, source) == grpc.StatusCode.RESOURCE_EXHAUSTED
    assert task_manager.runs == []
    # It's not left behind, as the CO may create it elsewhere...
    assert not meta_file.parent.exists()
    assert temp_snapshot.exists() == (source == RESTORE)
    # ...but its source stays
    assert source_meta.exists()
    assert (snapshots / "snap-1.img").exists()


def test_volume_stopped_before_its_image_is_discarded(meta_file, capacity):
    # e.g. cloning an in-use volume, which fails before the image is allocated
    capacity(SIZE - 1)
    write_meta(meta_file, ready=False)
    task_manager = TaskManager()

    assert create_volume(task_manager) == grpc.StatusCode.RESOURCE_EXHAUSTED
    assert task_manager.runs == []
    assert not meta_file.parent.exists()


def test_retry_restarts_volume_left_not_ready(meta_file, capacity):
    # e.g. cloning an in-use volume until the task ran out of retries and was dropped
    capacity(SIZE)
    write_meta(meta_file, ready=False)
    task_manager = TaskManager(on_run=lambda: write_meta(meta_file, ready=True))

    response = create_volume(task_manager)

    assert response.volume.volume_id == VOLUME_ID
    assert len(task_manager.runs) == 1


@pytest.mark.parametrize(
    "free, status",
    [
        pytest.param(SIZE, grpc.StatusCode.DEADLINE_EXCEEDED, id="fits"),
        pytest.param(SIZE - 1, grpc.StatusCode.RESOURCE_EXHAUSTED, id="does-not-fit"),
    ],
)
def test_retry_does_not_bring_back_deleted_volume(meta_file, capacity, free, status):
    # Kept for its snapshots: the GC would remove a volume created over it
    capacity(free)
    write_meta(meta_file, ready=False, deleted_at=1, gc_at=1)
    task_manager = TaskManager()

    assert create_volume(task_manager) == status
    assert task_manager.runs == []
    assert meta_file.exists()
