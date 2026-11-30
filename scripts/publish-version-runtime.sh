#!/usr/bin/env bash
# Local helper mirroring the inline publish job in publish-storage-version.yml.
# CI does not check out or execute repository scripts in the publish job.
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
proof="ghcr.io/${GITHUB_REPOSITORY,,}/storage:_publish-proof-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
trap 'docker image rm "$channel" "$proof" >/dev/null 2>&1 || true; rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
manifest_digest() {
  docker buildx imagetools inspect "$1" --format '{{printf "%s" .Manifest.Digest}}'
}
docker tag "$image" "$proof"
proof_pushed=$(docker push "$proof")
local_digest=$(awk '/digest: sha256:/ {print $3}' <<< "$proof_pushed")
[[ "$local_digest" =~ ^sha256:[a-f0-9]{64}$ ]]
if observed=$(manifest_digest "$channel" 2>"$DOCKER_CONFIG/lookup.err"); then
  [[ "$observed" == "$local_digest" ]] || {
    echo "Refusing to replace $channel ($observed) with qualified $local_digest" >&2
    exit 1
  }
  digest="$observed"
  echo "$channel already publishes $digest for $SOURCE_SHA" >> "$GITHUB_STEP_SUMMARY"
else
  error=$(cat "$DOCKER_CONFIG/lookup.err")
  if [[ "$error" == "ERROR: $channel: not found" || "$error" == "$channel: not found" ||
        "$error" == "no such manifest: $channel" || "$error" == "manifest unknown" ]]; then
    docker tag "$image" "$channel"
    pushed=$(docker push "$channel")
    printf '%s\n' "$pushed"
    digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
  else
    printf '%s\n' "$error" >&2
    exit 1
  fi
  [[ "$digest" == "$local_digest" ]]
  [[ "$(manifest_digest "$channel")" == "$digest" ]]
  echo "$channel publishes qualified $VERSION_TAG at $SOURCE_SHA" >> "$GITHUB_STEP_SUMMARY"
fi
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"