#!/usr/bin/env bash

# Runs Red Hat's preflight container certification checks on the rawfile-localpv
# image. Needs preflight, e.g. from nix-shell nix/preflight.nix, plus docker and jq.
#
# Usage: preflight.sh [IMAGE]
#   IMAGE  an image in the local docker daemon. Defaults to the test image,
#          building it first.
#
# Env:
#   PREFLIGHT_PLATFORMS         platforms to check (default: the docker host's)
#   PREFLIGHT_ALLOWED_FAILURES  checks allowed to fail (default: see below)
#   PREFLIGHT_ARTIFACTS         where preflight writes its logs and results (default: $TMPDIR/rawfile-preflight)
#   PREFLIGHT_REGISTRY_PORT     port of the throwaway local registry (default: 5000)

SCRIPT_DIR="$(dirname "$0")"

set -euo pipefail
source "$SCRIPT_DIR/common"

command -v preflight &>/dev/null || die 'preflight is not installed. Aborting.'
command -v jq &>/dev/null || die 'jq is not installed. Aborting.'

PLATFORMS="${PREFLIGHT_PLATFORMS:-linux/$(docker version -f '{{.Server.Arch}}')}"
# RunAsNonRoot: the driver mounts and loop-attaches devices, so it runs as root.
# BasedOnUbi: the production stage is FROM scratch with the rootfs copied in, so
# none of the base image's layer hashes survive for Red Hat's catalog lookup to
# match. Every other check passes today and is expected to keep passing.
ALLOWED_FAILURES="${PREFLIGHT_ALLOWED_FAIL	URES:-RunAsNonRoot,BasedOnUbi}"
ARTIFACTS="${PREFLIGHT_ARTIFACTS:-${TMPDIR:-/tmp}/rawfile-preflight}"
REGISTRY_PORT="${PREFLIGHT_REGISTRY_PORT:-5000}"
REGISTRY="rawfile-preflight-registry"

if [ $# -gt 0 ]; then
	IMAGE="$1"
else
	export CI_TEST=true
	"$SCRIPT_DIR/build.sh"
	IMAGE="$(build-image-uri "${CI_TEST_IMAGE_TAG}")"
fi

# preflight only pulls from registries, so the local image goes through a throwaway one.
docker run -d --rm -p "127.0.0.1:$REGISTRY_PORT:5000" --name "$REGISTRY" registry:2 >/dev/null
trap 'docker stop "$REGISTRY" >/dev/null' EXIT
REF="localhost:$REGISTRY_PORT/rawfile-localpv:preflight"
docker tag "$IMAGE" "$REF"
docker push "$REF" >/dev/null

rm -rf "$ARTIFACTS"
mkdir -p "$ARTIFACTS"
failed=0
for platform in ${PLATFORMS//,/ }; do
	arch="${platform#linux/}"
	mkdir -p "$ARTIFACTS/$arch"
	echo "Running preflight on $IMAGE for $arch"
	PFLT_ARTIFACTS="$ARTIFACTS" PFLT_LOGFILE="$ARTIFACTS/$arch/preflight.log" \
		preflight check container "$REF" --platform "$arch" --insecure >/dev/null
	# preflight exits 0 even when checks fail, so go by the results instead.
	unexpected=$(jq -r --arg allowed "$ALLOWED_FAILURES" \
		'($allowed | split(",")) as $ok | ((.results.failed // []) + (.results.errors // []))[].name | select(IN($ok[]) | not)' "$ARTIFACTS/$arch/results.json")
	if [ -n "$unexpected" ]; then
		echo "preflight failed for $arch: ${unexpected//$'\n'/, }"
		failed=1
	else
		echo "preflight passed for $arch (allowed failures: $ALLOWED_FAILURES)"
	fi
done
exit $failed
