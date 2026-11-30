#!/usr/bin/env bash
set -euo pipefail
: "${GITHUB_REPOSITORY:?}"
: "${GITHUB_SHA:?}"
SOURCE_SHA=${SOURCE_SHA:-$GITHUB_SHA}
: "${GH_TOKEN:?}"
: "${QUALIFIED_IMAGE_REF:?}"
: "${VERSION_TAG:?}"
[[ "$VERSION_TAG" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]
revision=$(gh api "repos/$GITHUB_REPOSITORY/commits/$VERSION_TAG" --jq .sha)
[[ "$revision" == "$SOURCE_SHA" ]]
image=$(docker image inspect "$QUALIFIED_IMAGE_REF" --format '{{.Id}}')
test "$(docker image inspect "$image" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')" = "$SOURCE_SHA"
export DOCKER_CONFIG=$(mktemp -d "$RUNNER_TEMP/storage-version-login.XXXXXX")
channel="ghcr.io/${GITHUB_REPOSITORY,,}/storage:$VERSION_TAG"
trap 'docker image rm "$channel" >/dev/null 2>&1 || true; rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
docker tag "$image" "$channel"
pushed=$(docker push "$channel")
printf '%s\n' "$pushed"
digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$(docker buildx imagetools inspect "$channel" --format '{{printf "%s" .Manifest.Digest}}')" == "$digest" ]]
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
echo "$channel publishes qualified $VERSION_TAG at $SOURCE_SHA" >> "$GITHUB_STEP_SUMMARY"