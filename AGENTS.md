# controlplane-core

Standing engineering, deployment, tagging, and AI workflow rules live in [FyberLabs/infra `AGENTS.md`](https://github.com/FyberLabs/infra/blob/main/AGENTS.md). Product design, architecture, and the feature roadmap live in [hyperme-sh/docs](https://github.com/hyperme-sh/docs).

## Core development

Runtime code lives under `src/api`. Preserve legacy alias module identity, settings,
session context, public routes and owner trust boundaries. Database migrations
remain owned by controlplane-db. Read README.md and run `bash scripts/check-package.sh`.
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

Standalone package CI qualifies the storage image against a disposable job database,
retains it under `ghcr.io/hyperme-sh/controlplane-core/storage:sha-<commit>-<run-id>-<attempt>`,
and advances `storage:latest` only when the qualification still belongs to current
main. Do not publish `:test`, `:prod`, or other channel aliases. Version tags
(`vMAJOR.MINOR.PATCH`) are created only through explicit release workflows, not
on every main push.

## Qualified version copy workflow

The main-only **Publish the qualified Core Storage version** workflow verifies an
existing authorized tag and exact main qualification in a read-only job. Only the
separate copy job has `packages: write`. It uses the qualifying run's retained
image tag and verifies the recorded digest without checking out source or rebuilding
the runtime.

Components never call, pin or import workflows or code from their parent or
consumer repository. The parent pulls the component's version-tagged artifact
and runs its own admission.

## Azure runtime publication

Publish the approved runtime version tag with the repository-scoped Writer.
Verify the digest that the version tag resolves to after publication.