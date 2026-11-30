# Releasing controlplane-core

Distribution is the qualified `ghcr.io/hyperme-sh/controlplane-core/storage`
container image. Deployments select a version tag (or the moving `test` channel);
digest values record provenance but are not the deployment selector.

## Moving TEST on main

Each push to `main` runs `.github/workflows/package.yml`. It validates the wheel,
qualifies the storage-only runtime image against a disposable job database, and
publishes `ghcr.io/hyperme-sh/controlplane-core/storage:test` when that revision
is still current on `main`.

## Version tags

Create an annotated or lightweight `vMAJOR.MINOR.PATCH` git tag on the revision to
release. A push of that tag runs `.github/workflows/release.yml`, which repeats the
same package and runtime qualification steps and publishes
`ghcr.io/hyperme-sh/controlplane-core/storage:vMAJOR.MINOR.PATCH`.

Patch tags may advance with each merge to `main`. Minor line or channel moves
require explicit owner approval before tagging.

Pull-request and tag pushes also run `.github/workflows/version-policy.yml` to
guard declared versions in `pyproject.toml` and `.github/version-policy.json`.

Spanopticon admits component images from these GHCR version tags in its own
release flow. This repository does not call, pin, or import any Spanopticon
workflow or code.

## Azure runtime mirror

Optional Azure promotion uses the main-only **Publish the qualified runtime version
to Azure** workflow (`.github/workflows/publish-azure-runtime.yml`). Supply the
authorized `vX.Y.Z` tag and the successful `package.yml` run that qualified that
source revision. The publisher checks that the GHCR version tag matches the
qualified digest, signs a manifest, and mirrors the image in the configured ACR
under the same version tag.

Public container clearance and remaining Apache publication work are tracked in
[FyberLabs/infra#993](https://github.com/FyberLabs/infra/issues/993).