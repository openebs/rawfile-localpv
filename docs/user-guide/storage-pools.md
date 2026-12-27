# User Guide: Storage Pools

Storage pools let each node offer one or more named storage locations (e.g. an NVMe
pool and an HDD pool), each backed by its own filesystem, with independent capacity
reservations. StorageClasses select a pool via the `storagePool` parameter, enabling
storage tiering.

## Configuring pools (Helm values)

Pools are defined per-release in the chart under `node.storagePools`, together with a
`node.defaultPool`:

```yaml
# values.yaml
node:
  defaultPool: hdd
  storagePools:
    hdd:
      path: /var/local/openebs/rawfile/hdd/
      # keep 10% of the backing disk free for the OS and other tenants
      reservedCapacity: "10%"
      reservedCapacityMode: plain
    nvme:
      path: /mnt/nvme/rawfile/
      # this pool may use at most (disk size - 20GiB)
      reservedCapacity: 20GiB
      reservedCapacityMode: subtract-from-total
```

```shell
helm upgrade rawfile-localpv rawfile-localpv/rawfile-localpv \
  -n openebs -f values.yaml
```

### Rules and validation

The node plugin validates pools at startup:

| Rule | Detail |
|---|---|
| Name | DNS-compatible, 3–63 characters |
| Path | Must exist/be creatable, unique per node |
| Backing filesystem | Each pool must live on a **distinct filesystem** — two pools on the same device are rejected |
| Default pool | `node.defaultPool` is required and must name one of the pools |

> [!NOTE]
> `node.dataDirPath` and the top-level `reservedCapacity` are **Removed**. If you
> still use them, Consider migrating to
> `node.storagePools` (see the
> [v0.13.0 upgrade notes](../install-guide.md#upgrading-to-v0130)) Before upgrading to the latest version.

### Reserved capacity semantics

`reservedCapacity` accepts a percentage (`"10%"`) or byte size (`20GiB`, `100GB`, …):

- **`plain`** (default): reserve space for *everything else but this pool* — the pool
  can grow until `reservedCapacity` is left free on the backing filesystem.
- **`subtract-from-total`**: cap the pool at `total - reservedCapacity` — effectively
  "this pool may grow up to that much".

Example on a 1TiB disk with `reservedCapacity: 100GiB`:

| Mode | Pool capacity |
|---|---|
| `plain` | grows until 100GiB is left free (≈ 924GiB usable) |
| `subtract-from-total` | capped at 1TiB − 100GiB = 924GiB… but expressed as "up to 100GiB less than the disk" |

## Copy-on-write (CoW) capable pools

Snapshots and clones are **cheap and consistent** when the pool's **backing
filesystem** (the filesystem hosting the pool path — not the filesystem inside the
volumes) supports copy-on-write/reflinks:

- **btrfs**: CoW-capable out of the box.
- **XFS**: must be created with reflink support enabled:

  ```shell
  mkfs.xfs -m reflink=1 /dev/<disk>
  ```

  Reflink is the default on recent `xfsprogs` (≥ 5.1); verify an existing filesystem
  with `xfs_info <mountpoint> | grep reflink` (`reflink=1`).
- **ext4**: no reflink support — snapshots/clones on ext4-backed pools perform a full
  data copy (consider `freezeFs: "true"` for consistency of in-use volumes).

The driver autodetects CoW support per pool; the REST API (`GET /v1/nodes/`) and
node logs report it per pool.

## Loop device block size

Volumes are attached to loop devices with Direct I/O, which only works when the loop
device's logical block (sector) size is at least the block size the pool's backing
storage takes for Direct I/O, e.g. 4096 bytes on disks with 4KiB logical sectors (4Kn) or
on ZFS. As this may differ between nodes, each volume's block size is detected on its
node when it's created, the way the kernel's loop driver does: from the Direct I/O
alignment the backing filesystem reports (`statx`, Linux 6.1+), else from the logical
block size of the filesystem's device. When neither is known (e.g. ZFS before Linux 6.1),
it's left to `losetup` (usually 512 bytes).

A StorageClass may set the block size of its volumes instead, with the
[`blockSize`](../storageclass.md#blocksize) parameter:

```yaml
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: rawfile-zfs
provisioner: rawfile.csi.openebs.io
volumeBindingMode: WaitForFirstConsumer
parameters:
  storagePool: zfs
  blockSize: "4096"
```

With a block size too small for Direct I/O, the loop device falls back to buffered I/O,
and the node plugin logs
`Direct I/O unsupported on this filesystem, attaching loops without it`. Check the block
size and Direct I/O of an attached volume with `losetup -l -O NAME,BACK-FILE,DIO,LOG-SEC`.
The backing file of a volume with a block size is rounded up to a multiple of it, as
`mkfs.xfs` refuses a device that ends with a partial block: a `1G` (10⁹ bytes) volume
with a 4096-byte block size takes 1000001536 bytes.

A filesystem may not mount on a device with a larger block size than the one it was
created on, so a volume keeps the block size it was created with, which is stored in its
metadata, even if its node's storage changes later. Volumes cloned or restored from a
snapshot take the block size of their source volume, and volumes created before the
block size was recorded keep `losetup`'s default.

## Using pools from StorageClasses

Create one StorageClass per tier:

```yaml
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: rawfile-nvme
provisioner: rawfile.csi.openebs.io
reclaimPolicy: Delete
volumeBindingMode: WaitForFirstConsumer
allowVolumeExpansion: true
parameters:
  csi.storage.k8s.io/fstype: xfs
  storagePool: nvme
---
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: rawfile-hdd
provisioner: rawfile.csi.openebs.io
reclaimPolicy: Delete
volumeBindingMode: WaitForFirstConsumer
allowVolumeExpansion: true
parameters:
  csi.storage.k8s.io/fstype: ext4
  storagePool: hdd
```

Or via chart values:

```yaml
storageClasses:
  - name: rawfile-nvme
    enabled: true
    volumeBindingMode: WaitForFirstConsumer
    allowVolumeExpansion: true
    reclaimPolicy: Delete
    fsType: xfs
    storagePool: nvme
  - name: rawfile-hdd
    enabled: true
    volumeBindingMode: WaitForFirstConsumer
    allowVolumeExpansion: true
    reclaimPolicy: Delete
    fsType: ext4
    storagePool: hdd
```

Then workloads simply pick the class:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: fast-db-data
spec:
  storageClassName: rawfile-nvme
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 50Gi
```

A StorageClass without `storagePool` uses the node's `defaultPool`. If the named pool
doesn't exist on a node, that node publishes **no storage capacity** for the class
(`GetCapacity` fails with `Invalid storage pool` — visible in the `csi-provisioner`
sidecar logs), so pods consuming such a PVC stay `Pending` with
`did not have enough free storage`. Keep pool definitions consistent across nodes
(or constrain workloads with node selectors).

## Observing pools

- **Metrics** (per node & pool): `rawfile_pool_capacity_bytes`,
  `rawfile_pool_remaining_capacity_bytes`, `rawfile_pool_reserved_capacity_bytes`,
  `rawfile_pool_volume_count`, and more — see [Monitoring](../monitoring.md).
- **Scheduler view**: `kubectl get csistoragecapacities -A` shows the per-node capacity
  published for scheduling.
- **REST API** (if enabled): `GET /v1/nodes/` lists every node's pools with capacity,
  reservation, and CoW support.

## Changing pool configuration

- **Adding a pool**: add it to `node.storagePools` and `helm upgrade`; node plugins
  pick it up on restart.
- **Changing `reservedCapacity`**: safe; only affects capacity accounting for new
  provisioning.
- **Moving/renaming a pool**: not supported in place — existing volumes reference their
  pool. Drain volumes first (delete/migrate PVCs), then change the configuration.
- **Removing a pool**: ensure no volumes remain in it before removing it from values.

## Related guides

- [Creating Volumes](./volumes.md)
- [StorageClass Configuration reference](../storageclass.md)
- [Architecture § Storage Pools](../architecture.md#storage-pools)
