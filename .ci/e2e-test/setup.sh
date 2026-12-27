#!/usr/bin/env bash

SCRIPT_DIR="$(dirname "$0")"

set -ex
source "$SCRIPT_DIR/../common"

TAG="${CI_TEST_IMAGE_TAG}"
if [ -n "${CI_RELEASE_TAG:-}" ]; then
	TAG="$CI_RELEASE_TAG"
	TAG_SUFFIX=
fi
URI="$(build-image-uri ${TAG})"
TAG="$(build-image-tag ${TAG})"

echo "Image URI: $URI"
echo "Image Tag: $TAG"

if [ -n "${CI_RELEASE_TAG:-}" ]; then
	docker pull "$URI"
fi

CLUSTER_NAME="$(kubectl config current-context)"
if [[ "$CLUSTER_NAME" =~ ^kind-rawfile.* ]]; then
	if [ -n "${CI_RELEASE_TAG:-}" ]; then
		# kind load docker-image imports all the platforms of the saved image. With Docker's containerd image store, a
		# pulled multi-platform image keeps its whole index but only the host platform's layers, so the import fails
		# (kubernetes-sigs/kind#3795): save only the host platform instead.
		ARCHIVE="$(mktemp "${RUNNER_TEMP:-/tmp}/rawfile-image.XXXXXX.tar")"
		trap 'rm -f "$ARCHIVE"' EXIT
		docker image save --platform "$(docker version -f '{{.Server.Os}}/{{.Server.Arch}}')" -o "$ARCHIVE" "$URI"
		kind load image-archive "$ARCHIVE" --name "${CLUSTER_NAME#kind-}"
	else
		kind load docker-image "$URI" --name "${CLUSTER_NAME#kind-}"
	fi
fi

CHART="$SCRIPT_DIR/../../deploy/helm/rawfile-localpv/"
if [ -n "${CI_CHART:-}" ]; then
	helm repo add rawfile-localpv "$CI_CHART"
	CHART="rawfile-localpv/rawfile-localpv --version ${TAG#v}"
fi

helm upgrade --wait \
	-n openebs --create-namespace -i rawfile-localpv \
	--set image.registry=$CI_REGISTRY,image.repository=$CI_IMAGE_REPO,image.tag=$TAG \
	--values "$SCRIPT_DIR/values.test.yaml" \
	$CHART

# Wait on the rollouts, not on all pods, which can include ones being deleted on upgrades
kubectl rollout status -n openebs deployment,daemonset -l app.kubernetes.io/instance=rawfile-localpv --timeout=5m
# A rollout completes while the old pods may still be terminating, so also wait for them to be gone
timeout 5m sh -c 'while kubectl get pods -n openebs -l app.kubernetes.io/instance=rawfile-localpv \
	-o jsonpath="{.items[*].metadata.deletionTimestamp}" | grep -q .; do sleep 1; done'
kubectl get pods -n openebs -o wide
