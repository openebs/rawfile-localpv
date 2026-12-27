import inspect
import json
from types import SimpleNamespace

import grpc
import pytest
import rawfile_servicer
import utils.storage_pool
from config import config
from csi import csi_pb2
from rawfile_servicer import RawFileControllerServicer, RawFileNodeServicer
from utils.task_manager import TaskName
from utils.volume_manager import manager as volume_manager

VOLUME_ID = "pvc-1"
LOOP_DEV = "/dev/loop0"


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
    """Records the tasks run, and marks the volume as ready at once."""

    def __init__(self, meta_dir):
        self.meta_dir = meta_dir
        self.tasks = []

    def run_task(self, task, *args):
        self.tasks.append((task, args))
        (self.meta_dir / args[0]).mkdir()
        (self.meta_dir / args[0] / "disk.meta").write_text(json.dumps({"ready": True}))


@pytest.fixture
def task_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(config.csi_driver, "metadata_dir", tmp_path, raising=False)
    monkeypatch.setattr(config.csi_driver, "default_pool", "default", raising=False)
    monkeypatch.setattr(
        config.csi_driver,
        "storage_pools",
        {"default": SimpleNamespace(path=tmp_path)},
        raising=False,
    )
    monkeypatch.setattr(utils.storage_pool, "get_capacity", lambda _: 2**40)
    return TaskManager(tmp_path)


def create_volume(task_manager, parameters, context=None):
    return RawFileControllerServicer(task_manager=task_manager).CreateVolume(
        csi_pb2.CreateVolumeRequest(
            name=VOLUME_ID,
            capacity_range=csi_pb2.CapacityRange(required_bytes=2**30),
            parameters=parameters,
            accessibility_requirements=csi_pb2.TopologyRequirement(
                preferred=[csi_pb2.Topology(segments={"hostname": "node-1"})]
            ),
        ),
        context or Context(),
    )


def requested_block_size(task_manager):
    ((task, args),) = task_manager.tasks
    assert task == TaskName.CREATE_VOLUME
    arguments = inspect.signature(volume_manager.create_volume).bind(*args).arguments
    return arguments["block_size"]


@pytest.mark.parametrize(
    "parameters,block_size",
    [({}, None), ({"blockSize": ""}, None), ({"blockSize": "4096"}, 4096)],
)
def test_create_volume_with_storage_class_block_size(
    task_manager, parameters, block_size
):
    response = create_volume(task_manager, parameters)

    assert response.volume.volume_id == VOLUME_ID
    assert requested_block_size(task_manager) == block_size


@pytest.mark.parametrize("block_size", ["0", "256", "4000", "8192", "4k", "-512"])
def test_create_volume_with_invalid_block_size(task_manager, block_size):
    context = Context()

    with pytest.raises(Aborted):
        create_volume(task_manager, {"blockSize": block_size}, context)

    assert context._state.code == grpc.StatusCode.INVALID_ARGUMENT
    assert task_manager.tasks == []


@pytest.mark.parametrize("block_size", [None, 4096])
def test_stage_attaches_with_volume_block_size(tmp_path, monkeypatch, block_size):
    monkeypatch.setattr(config.csi_driver, "metadata_dir", tmp_path, raising=False)
    img_file = tmp_path / "disk.img"
    meta = {"img_file": img_file.as_posix(), "ready": True}
    # Volumes created before the block size was recorded have none in their metadata
    if block_size:
        meta["block_size"] = block_size
    (tmp_path / VOLUME_ID).mkdir()
    (tmp_path / VOLUME_ID / "disk.meta").write_text(json.dumps(meta))
    attached = []

    def fake_attach_loop(file, block_size=None):
        attached.append((file, block_size))
        return LOOP_DEV

    monkeypatch.setattr(rawfile_servicer, "attach_loop", fake_attach_loop)
    staging = tmp_path / "block"
    staging.mkdir()

    RawFileNodeServicer("node-1").NodeStageVolume(
        csi_pb2.NodeStageVolumeRequest(
            volume_id=VOLUME_ID, staging_target_path=staging.as_posix()
        ),
        None,
    )

    assert attached == [(img_file, block_size)]
    assert (staging / "dev").readlink().as_posix() == LOOP_DEV
