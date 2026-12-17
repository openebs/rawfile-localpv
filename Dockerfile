# check=skip=InvalidDefaultArgInFrom
# rawfile-localpv container image, built on Red Hat Hummingbird FIPS images.
#
# Stages:
#   runtime   - hi/python:<ver>-fips: FIPS-enabled Python runtime. Ships no
#               shell or package manager, so the OS tools rawfile shells out to
#               are added with `dnf --installroot` in the builder (keeping the
#               rpmdb consistent) and the result becomes the final image.
#   builder   - BASE_IMAGE (Dockerfile.base: builder image, toolchain, Poetry
#               and the grpcio wheel compiled against the FIPS OpenSSL) plus
#               the Python deps, the cffi fallocate helper, the protobuf stubs
#               and the assembled runtime rootfs.
#   openssl-fips-test - Chainguard's openssl-fips-test, built from BASE_IMAGE.
#   production- the assembled rootfs, venv and application.
#
# Build with .ci/build.sh, which supplies BASE_IMAGE (see .ci/common).
#
# FIPS: OpenSSL in these images runs with the FIPS provider active and
# `default_properties = fips=yes` (crypto-policies state FIPS). Python's
# ssl/hashlib and the source-built grpcio all go through that libcrypto.
#
# Image pins: upstream images are pinned by digest and bumped together by
# Dependabot (grouped, weekly; Dockerfile.base included), so builder and
# runtime always come from the same Hummingbird publish, builds are
# reproducible from the commit, and an upstream rebuild is a reviewed PR
# rather than a silent change.
#
# BASE_IMAGE deliberately has no default so a bare `docker build` fails
# instead of guessing a base; the check directive at the top of this file
# silences the linter warning about that.
ARG BASE_IMAGE

# registry.access.redhat.com/hi/python:3.14-fips
FROM registry.access.redhat.com/hi/python:3.15-fips@sha256:4c6dc06a53dc996c50cd7db1bd9291d67927956360408aba37e1af2aeaa68f9d AS runtime

FROM ${BASE_IMAGE} AS builder
WORKDIR $PYSETUP_PATH
COPY ./poetry.lock ./pyproject.toml ./
# Seed the venv with the base image's grpcio wheel; Poetry then sees the locked
# version installed and does not fetch the BoringSSL wheel from PyPI. (pip's
# direct_url.json for a local wheel would make Poetry treat it as a different
# source and reinstall it.)
RUN python3 -m venv "$VENV_PATH" && \
    pip install -q --no-deps /wheels/grpcio-*.whl && \
    rm -f "$VENV_PATH"/lib*/python3.*/site-packages/grpcio-*.dist-info/direct_url.json && \
    poetry install --only main,build --no-root

# Fail the build if grpcio is not linked against the system (FIPS) OpenSSL.
RUN CYGRPC="$(find "$VENV_PATH" -name 'cygrpc*.so' | head -n1)" && \
    test -n "$CYGRPC" && \
    ldd "$CYGRPC" | grep -q 'libssl\.so' && \
    ldd "$CYGRPC" | grep -q 'libcrypto\.so' && \
    ! nm -D "$CYGRPC" | grep -qi 'boringssl' && \
    python -c 'import grpc; print("grpcio", grpc.__version__, "linked to system OpenSSL")'

COPY ./rawfile /rawfile
WORKDIR /rawfile
RUN python -m \
    grpc_tools.protoc \
    --proto_path=protos/ \
    protos/csi.proto \
    --grpc_python_out=csi/ \
    --python_out=csi/ \
    --pyi_out=csi/ && \
    python -m \
    grpc_tools.protoc \
    --proto_path=protos/ \
    protos/internal.proto \
    --grpc_python_out=internal/ \
    --python_out=internal/ \
    --pyi_out=internal/ && \
    python utils/fallocate/build.py

# Slim the venv: drop the stub generator (build group) and pip, and strip
# debug symbols from the extension modules.
# Then precompile bytecode: the runtime sets PYTHONDONTWRITEBYTECODE and Poetry
# does not compile, so without this every process compiles all sources at
# startup and the compiler's peak memory stays resident (~55MiB RSS per
# process). checked-hash keeps the .pyc valid regardless of the file mtimes
# after COPY.
RUN cd $PYSETUP_PATH && \
    poetry sync --only main --no-root && \
    python -m pip uninstall -y pip setuptools wheel && \
    find "$VENV_PATH" /rawfile -name '*.so*' -type f -exec strip --strip-unneeded '{}' + && \
    python -m compileall -q -j0 --invalidation-mode checked-hash "$VENV_PATH" /rawfile

# Assemble the runtime rootfs: the runtime image plus the OS tools rawfile
# needs (sh/bash, mount/umount/losetup/blkid/findmnt/blockdev/fsfreeze, ext4,
# xfs and btrfs tooling, cp --reflink).
# The OpenSSL FIPS provider is pinned to the CMVP validated one, module
# 3.0.7-395c1a240fbfffd8 (#5573): the runtime image ships a later build, rebuilt
# for CVE-2026-31790 and submitted to NIST, but not validated yet.
# The builder's dnf repo and releasever must match the runtime rootfs, so fail
# early if the two pins drifted onto different Hummingbird publishes.
COPY --from=runtime / /rootfs
RUN builder="$(. /etc/os-release && echo "$VERSION_ID")" && \
    runtime="$(. /rootfs/etc/os-release && echo "$VERSION_ID")" && \
    if [ "$builder" != "$runtime" ]; then \
      echo "Hummingbird version mismatch: builder $builder, runtime $runtime" >&2; exit 1; \
    fi && \
    dnf -q -y \
    --installroot=/rootfs \
    --releasever="$runtime" \
    --setopt=install_weak_deps=0 \
    --setopt=tsflags=nodocs \
    install bash coreutils util-linux e2fsprogs xfsprogs btrfs-progs ncurses-libs \
      openssl-fips-provider-3.0.7-1.1.hum1 openssl-fips-provider-so-3.0.7-1.1.hum1 && \
    dnf -q -y --installroot=/rootfs remove python3-pip && \
    dnf -q -y --installroot=/rootfs clean all && \
    rm -rf /rootfs/var/cache/dnf /rootfs/var/cache/libdnf5 /rootfs/var/log/dnf* /rootfs/var/log/hawkey* /rootfs/var/lib/dnf && \
    rm -rf /rootfs/usr/share/locale/* && \
    find /rootfs/usr/lib64/python3.* -name '*.opt-[12].pyc' -delete

# The image runs FIPS-only: openssl.cnf includes /etc/pki/tls/openssl.d, whose
# fips-provider-enable.cnf loads only the FIPS (+ base) provider with fips=yes.
# openssl-no-fips.cnf is the same config without that include, used via
# OPENSSL_CONF when the chart disables FIPS mode.
RUN grep -qx '\.include /etc/pki/tls/openssl.d' /rootfs/etc/pki/tls/openssl.cnf && \
    sed '/^\.include \/etc\/pki\/tls\/openssl\.d$/d' /rootfs/etc/pki/tls/openssl.cnf \
      > /rootfs/etc/pki/tls/openssl-no-fips.cnf

# Make sure the tools rawfile shells out to are present and resolvable.
RUN chroot /rootfs /bin/bash -eu <<'EOF'
for b in bash mount umount losetup blkid findmnt blockdev fsfreeze cp \
         mkfs.ext4 resize2fs mkfs.btrfs btrfs \
         mkfs.xfs xfs_growfs xfs_freeze xfs_io xfs_info xfs_db xfs_repair; do
    path=$(command -v "$b") || { echo "missing: $b" >&2; exit 1; }
    if ldd "$path" 2>/dev/null | grep -q 'not found'; then
        echo "unresolved shared libraries in $path:" >&2
        ldd "$path" | grep 'not found' >&2
        exit 1
    fi
done
EOF

# Chainguard's openssl-fips-test, to check OpenSSL's FIPS mode in the image (e.g. with linux-utils' fips-check). It
# dlopens libcrypto, and is built on the same Hummingbird publish as the runtime image, so it tests the image's glibc
# and OpenSSL.
FROM ${BASE_IMAGE} AS openssl-fips-test
ADD https://github.com/chainguard-sandbox/openssl-fips-test.git#fd36cce97e189a876dfbf4a6cc2a4b581bfea967 /src
# linux-utils' patch adds RHEL 9's validated FIPS provider (CMVP #5573) to the certificates it reports.
ADD https://github.com/openebs/linux-utils.git#97371518f9997785298deb06c1425d1ced6186f0 /linux-utils
RUN dnf -y -q --setopt=install_weak_deps=0 install patch \
 && patch -d /src -p1 < /linux-utils/.github/actions/fips-check/openssl-fips-test-rhel.patch \
 && make -s -C /src

FROM scratch AS production
COPY --from=builder /rootfs/ /

ENV PATH=/opt/pysetup/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYSETUP_PATH=/opt/pysetup \
    VENV_PATH=/opt/pysetup/.venv

COPY --from=builder /opt/pysetup/.venv /opt/pysetup/.venv
COPY --from=builder /rawfile /rawfile
COPY docker-entrypoint.sh /docker-entrypoint.sh
# /licenses is where Red Hat container certification expects the image to carry
# its terms; the directory must exist and hold at least one non-empty file.
COPY LICENSE /licenses/
COPY --from=openssl-fips-test /src/openssl-fips-test /usr/local/bin/

# Fail the build if FIPS mode is not active and enforced in the final image.
RUN python - <<'EOF'
import hashlib, ssl, sys
print(ssl.OPENSSL_VERSION)
try:
    hashlib.md5(b"x")
except ValueError:
    pass
else:
    sys.exit("MD5 usable for security: FIPS mode is NOT enforced")
hashlib.md5(b"x", usedforsecurity=False)
hashlib.sha256(b"x")
ssl.create_default_context()
import grpc
print("FIPS mode enforced; grpcio", grpc.__version__)
EOF
# And with Chainguard's openssl-fips-test: the FIPS provider is available, used by default and blocks HMAC-MD5.
RUN openssl-fips-test

WORKDIR /rawfile

ARG IMAGE_TAG
ARG PROVISIONER_VERSION
ENV PROVISIONER_VERSION=${PROVISIONER_VERSION}

# Labels required by Red Hat (OpenShift) container certification.
LABEL name="openebs/rawfile-localpv" \
      vendor="OpenEBS" \
      maintainer="OpenEBS Maintainers" \
      version="${PROVISIONER_VERSION:-develop}" \
      release="${IMAGE_TAG:-develop}" \
      summary="OpenEBS RawFile LocalPV CSI Driver" \
      description="CSI driver that provisions local persistent volumes as raw files on a host filesystem, attached to pods through loop devices" \
      url="https://openebs.io" \
      io.k8s.display-name="OpenEBS RawFile LocalPV Driver" \
      io.k8s.description="CSI driver that provisions local persistent volumes as raw files on a host filesystem, attached to pods through loop devices"

# rawfile mounts and loop-attaches devices; the pod runs privileged as root.
USER 0

ENTRYPOINT ["/docker-entrypoint.sh"]

CMD ["csi-driver"]
