# Releasing controlplane-core

Core owns the standalone `ghcr.io/hyperme-sh/controlplane-core/storage` image.
Main package CI builds and qualifies it once, retains it under
`sha-<commit>-<run-id>-<attempt>`, and advances the moving `storage:test` channel
when the qualification still belongs to current main. Wheels and source
archives are build inputs for the runtime image.

After the owner explicitly authorizes a stable version, dispatch
[**Publish the qualified Core Storage version**](https://github.com/hyperme-sh/controlplane-core/actions/workflows/publish-storage-version.yml)
from main with the existing Git version tag `vMAJOR.MINOR.PATCH`. The workflow
finds the successful main package run for that commit and refuses missing or
ambiguous qualification. The retained tag must have been published by that run. The publisher copies the retained tag to the
authorized GHCR version after verifying its source and recorded digest. An
existing version tag must match the same qualified manifest.

For a separately authorized Azure mirror, use **Publish the qualified runtime
version to Azure** with the same version. This workflow
verifies the existing GHCR version tag, attests the publication manifest, and
copies it to ACR under the same version.

Spanopticon selects the published version tag and handles its own admission.
See [release compatibility](release-policy.md) for the owner contracts.
