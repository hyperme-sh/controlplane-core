#!/usr/bin/env bash
set -euo pipefail
: "${GITHUB_REPOSITORY:?}"
: "${GITHUB_SHA:?}"
: "${GH_TOKEN:?}"
: "${QUALIFIED_IMAGE_REF:?}"
current=$(gh api "repos/$GITHUB_REPOSITORY/commits/main" --jq .sha)
if [[ "$current" != "$GITHUB_SHA" ]]; then
  echo 'Superseded qualified build retained locally; latest channel unchanged'
  exit 0
fi
image=$(docker image inspect "$QUALIFIED_IMAGE_REF" --format '{{.Id}}')
[[ "$(docker image inspect "$image" --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')" = "$GITHUB_SHA" ]]
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d "$RUNNER_TEMP/storage-channel-login.XXXXXX")
repository="ghcr.io/${GITHUB_REPOSITORY,,}/storage"
retained="$repository:sha-$GITHUB_SHA-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
channel="$repository:latest"
trap 'docker image rm "$retained" "$channel" >/dev/null 2>&1 || true; rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin

manifest_digest() {
  docker buildx imagetools inspect "$1" --format '{{printf "%s" .Manifest.Digest}}'
}

if manifest_digest "$retained" > /dev/null 2>"$DOCKER_CONFIG/lookup.err"; then
  echo 'The qualification tag already exists' >&2
  exit 1
fi
error=$(cat "$DOCKER_CONFIG/lookup.err")
if [[ "$error" != "ERROR: $retained: not found" && "$error" != "$retained: not found" &&
      "$error" != "no such manifest: $retained" && "$error" != "manifest unknown" ]]; then
  printf '%s\n' "$error" >&2
  exit 1
fi
docker tag "$image" "$retained"
pushed=$(docker push "$retained")
printf '%s\n' "$pushed"
digest=$(awk '/digest: sha256:/ {print $3}' <<< "$pushed")
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$(manifest_digest "$retained")" == "$digest" ]]
docker pull "$retained"
[[ "$(docker image inspect "$retained" --format '{{.Id}}')" = "$image" ]]

current=$(gh api "repos/$GITHUB_REPOSITORY/commits/main" --jq .sha)
if [[ "$current" == "$GITHUB_SHA" ]]; then
  docker buildx imagetools create --prefer-index=false --tag "$channel" "$retained"
  [[ "$(manifest_digest "$channel")" == "$digest" ]]
  echo "$channel tracks qualified main $GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"
fi
[[ "$(manifest_digest "$retained")" == "$digest" ]]
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
