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
manifest_digest() {
  docker buildx imagetools inspect "$1" --format '{{printf "%s" .Manifest.Digest}}'
}
revision_label() {
  docker buildx imagetools inspect "$1" --format '{{ index .Image.Config.Labels "org.opencontainers.image.revision" }}'
}
if observed=$(manifest_digest "$channel" 2>"$DOCKER_CONFIG/lookup.err"); then
  remote_revision=$(revision_label "$channel")
  if [[ "$remote_revision" == "$SOURCE_SHA" ]]; then
    digest="$observed"
    echo "$channel already publishes $digest for $SOURCE_SHA" >> "$GITHUB_STEP_SUMMARY"
  else
    echo "Refusing to replace $channel (revision $remote_revision) with $SOURCE_SHA" >&2
    exit 1
  fi
else
  docker tag "$image" "$channel"
  error=$(cat "$DOCKER_CONFIG/lookup.err")
  if [[ "$error" == "ERROR: $channel: not found" || "$error" == "$channel: not found" ||
        "$error" == "no such manifest: $channel" || "$error" == "manifest unknown" ]]; then
    pushed=$(docker push "$channel")
    printf '%s\n' "$pushed"
    digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
  else
    printf '%s\n' "$error" >&2
    exit 1
  fi
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  [[ "$(manifest_digest "$channel")" == "$digest" ]]
  echo "$channel publishes qualified $VERSION_TAG at $SOURCE_SHA" >> "$GITHUB_STEP_SUMMARY"
fi
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"