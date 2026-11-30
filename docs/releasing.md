# Releasing controlplane-core

This repository has no package or wheel distribution and no standalone container image. Service releases are the container images of the consuming services, tagged with channel or version tags only.

Pull-request version policy still checks the declared version line. The owner version policy runs on tag pushes. The former package release-channel workflow has been removed.

Public container publication and the remaining Apache repositories are tracked in [FyberLabs/infra#993](https://github.com/FyberLabs/infra/issues/993).
