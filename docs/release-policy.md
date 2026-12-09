# Release compatibility

The version policy tracks the owning package line and frozen dependency
versions. Main package CI validates the owner contracts and qualifies the
standalone Storage image. Maintain compatibility within a patch line. Prepare
and validate declared package contracts with the owner checks when the package
version changes.

Stable publication verifies the existing version tag, source package version,
and exact main qualification run. It checks the retained image's source
revision and qualified manifest digest before copying it, and rejects an
existing version tag with different bytes. Spanopticon admits the published
version in its own pipeline.

See [releasing](releasing.md) for channel behavior and version publication.

The original qualification record for published release 434685673 includes the immutable source revision, qualification run, and published asset digests. [Archived release evidence](https://github.com/hyperme-sh/controlplane-core/blob/a8bdaf97a434355f1e5ddec7dc4c53767daf3f40/releases/qualification/snapshots/f75718584de811a1ef9fcc9226a67f073577b464/provenance.json) · [Complete archived snapshot](https://github.com/hyperme-sh/controlplane-core/tree/a8bdaf97a434355f1e5ddec7dc4c53767daf3f40/releases/qualification/snapshots/f75718584de811a1ef9fcc9226a67f073577b464)
