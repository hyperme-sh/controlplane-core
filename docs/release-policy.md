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
