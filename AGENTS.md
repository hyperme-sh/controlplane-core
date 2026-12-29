# controlplane-core

Standing engineering, deployment, tagging, and AI workflow rules live in [FyberLabs/infra `AGENTS.md`](https://github.com/FyberLabs/infra/blob/main/AGENTS.md). Product design, architecture, and the feature roadmap live in [hyperme-sh/docs](https://github.com/hyperme-sh/docs).

## Core development

Runtime code lives under `src/api`. Preserve legacy alias module identity, settings,
session context, public routes and owner trust boundaries. The remaining Core
monolith migration chain lives in [controlplane-db](https://github.com/hyperme-sh/controlplane-db).
Plane owns the data plane; see
[D19](https://github.com/hyperme-sh/docs/blob/main/design/v0-plus-design-paper.md#d19-data-plane-and-control-plane).
Broader design lives in [hyperme-sh/docs](https://github.com/hyperme-sh/docs). Some
connectors still use direct SQL or are only partly converted through Plane; that
work is unfinished. Read README.md and run `bash scripts/check-package.sh`.
Keep immutable dependency pins in standard metadata and `uv.lock`. Consumer service
and live-provider validation remain separate from package checks.

## Public dependency preparation

PR and main qualify real locked dependencies anonymously without an App token or
an environment credential. The fixture lane remains a separate contract check.
Build-local packages are inputs to the storage container, not service distribution
archives. Do not upload them to Actions. Full history, dependency notices and
every-layer review remain separate publication work; anonymous installation alone
does not grant public clearance.

## Container publication on main

CI allocates patch tags and publishes the storage image to GHCR and ACR.

Components never call, pin or import workflows or code from their parent or
consumer repository. The parent pulls the component's version-tagged artifact
and runs its own admission.

## Azure runtime publication

Publish the version tag and latest automatically with the repository-scoped Writer. Digest comparisons are advisory.
