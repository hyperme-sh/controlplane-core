# controlplane-core

`controlplane-core` 0.1.5 is the shared Python library behind the Spanopticon
control-plane HTTP application. Its import name is `api`. It assembles the
FastAPI process (tenants, accounts, billing, operator console, and domain
events) and keeps the historical `api.*` modules pointed at the current
[controlplane-api](https://github.com/hyperme-sh/controlplane-api),
[controlplane-identity](https://github.com/hyperme-sh/controlplane-identity),
and [controlplane-tenancy](https://github.com/hyperme-sh/controlplane-tenancy)
packages.

## Why

Spanopticon services and Hypermesh callers share one settings object, one
request-scoped database session, and one tenant context. Auth, API keys, ACL,
and the edge each run their own process, and each of those processes has to
resolve the same Keycloak token, the same Postgres row-level security setting,
and the same domain-event envelope. This library is that shared surface. The
`api` import name is what those services already call, so a settings or session
change stays in one module object instead of drifting across copies.

## How it works

The wheel installs the `api` package. A compatibility module replaces itself
with the installed implementation, so `import api.core.config` and
`import controlplane_api.config` are the same module in one process. The same
pattern covers identity and tenancy:

| Legacy import | Implementation |
| --- | --- |
| `api.core.config`, logging, exceptions, health, version, metrics, permissions | `controlplane-api` 0.23.1 |
| `api.infrastructure.security.keycloak_jwt`, tenant-session JWT, API-key exchange JWT, internal tokens, portal controls | `controlplane-identity` 0.16.0 |
| `api.infrastructure.persistence.db_session`, tenant GUC, tenant membership | `controlplane-tenancy` 0.14.0 |

Code that still lives in this repository is the application around those
libraries:

- `api.app` is the FastAPI application. On startup it opens an async SQLAlchemy
  engine through `controlplane-db`, installs the request session, seeds platform
  roles, and starts the tenant event publisher.
- HTTP routes are mounted at `/api/v1`: health, tenants, features, branding,
  app configuration, account, security, dashboard, roles, permissions, storage,
  AI, products, prices, billing, Stripe, invoices, notifications, audit logs,
  and SSO. `GET /version` is registered on the application itself.
  Interactive docs are at `/docs`. Authenticated routes expect a Keycloak
  access token for the `controlplane` realm.
- Each request gets a database session and, when tenancy is enabled, the
  Postgres `app.current_tenant_id` setting. Health probes
  (`/api/v1/health` and `/api/v1/health/`) skip tenant resolution so a container
  IP in the `Host` header still returns readiness.
- `POST /api/v1/tenants/` provisions the tenant's default roles and initial
  admin in the same request transaction as the tenant. The request handles the
  admin password. The PostgreSQL domain job receives only the tenant ID and
  subdomain.
- The operator console domain (`api.domain.operator`) holds bans, claim checks,
  operator mail, peer-plane rows, and the operator population map. Console
  access requires an explicit `operator:console` permission. Host and renter
  product groups are recorded separately and do not open the console.
- Tenant domain events use the business session and the consuming service's
  Postgres `service_outbox`. `publish_in_session` never commits; async callers
  use `session.run_sync`. `publish` requires `bind_outbox_session`, and a stable
  business operation UUID is required as `correlation_id`. Retrying identical
  facts keeps one event ID; changing facts for that operation is refused.
  The consuming service installs the outbox through its own migration chain;
  Core does not create schema at startup. The shared log and cloud message bus
  are not publishing options.
- OIDC login projects an authenticated identity; it does not create tenant
  membership and does not emit `user.created.v1`. Auth delegates tenant enrollment
  and switching to the User owner. Only actual tenant-user creation emits that
  event. Identity lookup, existing network authority and tenant profile rules
  remain separate. See [the traced boundary](docs/tenant-event-boundary.md).
- Schema migrations stay in
  [controlplane-db](https://github.com/hyperme-sh/controlplane-db) 0.1.0.
  The synchronous operator ban check asks the User owner for the current
  tenant-scoped decision via `POST /api/v1/internal/host-authority` with
  operation `bans`, supported by User v0.1.2. Configure
  `HOST_IDENTITY_OWNER_URL` with the trusted User origin and
  `HOST_IDENTITY_OWNER_TOKEN_FILE` with the existing host-authority credential.
  Each request sends one user, group, or device UUID and checks the returned
  tenant and request ID. The door denies access when the authority is
  unconfigured, unavailable, or returns an invalid decision.
- When [controlplane-edge](https://github.com/hyperme-sh/controlplane-edge) is
  installed in the same environment, startup also runs its gRPC server and
  registers gateway middleware, aggregated OpenAPI, and GraphQL.
  `python -m controlplane_edge.main` starts the Prometheus metrics server and
  then serves this `api.app`. User, group, and organization HTTP is forwarded
  by that edge to user-service; those prefixes are left unmounted here.

`GET /api/v1/health/` returns `{"status":"Ok"}`. The edge process sets
`CPEDGE_HYPERMESH_SERVICE_URL`. With that variable set, the same route probes
`{url}/api/v1/hypermesh/catalog` and answers `503` with
`{"status":"hypermesh unreachable"}` when hypermesh-service does not answer.

## Practical use

### Tenant storage provider deployment

`api.storage.configure_provider` is an explicit deployment command, separate
from application startup and the tenant administrator API. It consumes a private
JSON file containing version 1, the declared tenant ID and network, provider
`azure`, account, container, and connection string. The invoking deployment must
provide the expected tenant and network independently and use the dedicated
`PLANE_STORAGE_DEPLOY_TOKEN` with a private HTTPS origin in `HYPERMESH_PLANE_URL`
or `PLANE_SERVICE_URL`. The file must belong to the process user with mode 0400
or 0600. Provider credentials never appear in command arguments or output.

Provider administration, experiment configuration, object, record and replay
requests use Plane for provider settings without opening a local database
session. Media and group operations still require the Storage pool at startup.

Plane requires an active tenant and owns the transaction. The runtime uses
`PLANE_STORAGE_READ_TOKEN` for active credentials and `PLANE_STORAGE_ADMIN_TOKEN`
for masked lists, changes and resets. Supply distinct credentials for each role.
The command never creates tenants or changes grants. It permits only HTTPS Azure public-cloud Blob endpoints
whose account matches the declaration, and verifies that the container is private
before writing settings. All writes use one tenant-locked database transaction.

Initial configuration refuses existing administrator-managed settings. Repeated
identical deployment is unchanged; credential rotation requires the SHA-256
returned by the previous successful configuration. Rotation cannot move the
account or container. Administrator changes, disabled providers, missing prior
configuration, and competing providers require explicit administrator resolution.
The result contains only `changed` and the configuration fingerprint. This command
does not grant product API keys or expose provider credentials to product apps.

CI checks the Plane HTTP contract with isolated transports. Plane owns the database contracts.

Python 3.13 and [uv](https://docs.astral.sh/uv/) 0.11.26. Dependency revisions
are pinned in `pyproject.toml` and `uv.lock`. The pinned repositories are
public.

```sh
uv sync --frozen
```

Apply the controlplane-db migrations to the database before the process starts.
Startup seeds platform roles and expects those tables to exist. Settings load
from the environment and from `.env` (`api.core.config`, a
`pydantic-settings` model). Replace the development token secrets before any
shared deployment.

```sh
export DATABASE_URL='postgresql+asyncpg://controlplane:controlplane@127.0.0.1:5432/controlplane'
export SERVICE_NAME='controlplane'
export FASTAPI_ENV='development'
export KEYCLOAK_ISSUER='http://127.0.0.1:8081/realms/controlplane'
export KEYCLOAK_JWKS_URL='http://127.0.0.1:8081/realms/controlplane/protocol/openid-connect/certs'
uv run uvicorn api:app --host 127.0.0.1 --port 8000
```

Core serves HTTP responses directly, with no shared response cache.
`GET /api/v1/health/` and `GET /version` do not require a bearer token.
Account, tenant, and billing routes do.

The Core HTTP process also runs the job worker against `controlplane_core.jobs`
in its existing database. Apply the [controlplane-db Core job schema](https://github.com/hyperme-sh/controlplane-db/pull/65)
with the restricted runtime role before starting this build. Tenant mutations
and their jobs commit together. Core claims due rows with `FOR UPDATE SKIP
LOCKED`. Failed jobs retry after one minute and stop after five attempts.
Provider calls can repeat if the worker stops before the database commits.
Audit report file reads and spreadsheet generation run on one background thread
per HTTP process.

```sh
curl -sS http://127.0.0.1:8000/api/v1/health/
curl -sS http://127.0.0.1:8000/version
```

`GET /version` reports `service` from `SERVICE_NAME`, plus `git_sha` (`GIT_SHA`,
then `SOURCE_SHA`, then `HYPERMESH_SOURCE_SHA`) and `built_at`.

With the edge package installed in the same environment:

```sh
export PORT=8000
uv run python -m controlplane_edge.main
```

That launcher binds Prometheus on `METRICS_PORT` (default `9100`) unless
`METRICS_ENABLED=0`. `uvicorn api:app` installs the in-process HTTP metrics
middleware and does not bind that port by itself.

## How Hypermesh uses it

Hypermesh lease, ticket, and tunnel HTTP is served by hypermesh-service.
This library is the shared control-plane code on that path: settings, identity
aliases, the operator ban book, and process metrics. Callers below are the
current public services that depend on `controlplane-core`.

**Renter keys and chat.** [api-keys-service](https://github.com/hyperme-sh/api-keys-service)
reads `HYPERMESH_INTERNAL_TOKEN` from the shared settings object
(`api.core.config.settings`). On mint it `POST`s the key's SHA-256 fingerprint
to `{HYPERMESH_CONTROL_PLANE_URL}/api/v1/hypermesh/internal/renter-key-fingerprints`
with `X-Internal-Token` and `X-Tenant-ID`. Revoke uses
`.../renter-key-fingerprints/revoke` (and the IR revoke path for an IR key).
Lookup of the tenant's active lease is
`GET .../api/v1/hypermesh/internal/mapped-lease`.
[hypermesh-gateway](https://github.com/hyperme-sh/gateway) pulls the
cross-tenant fingerprint index with the same token:

`GET {HYPERMESH_CONTROL_PLANE_URL}/api/v1/hypermesh/internal/renter-key-index`

The gateway default base URL is `http://hypermesh-service:8000`. Renter chat
on the gateway verifies a portal JWT or an API-key-exchange JWT locally
through `api.infrastructure.security.api_key_exchange_jwt`. After a ticket is
issued, that chat path uses the cached signed ticket and the standing
WireGuard peer.

**Gateway control-plane hop.** The gateway's other plane calls use a service
bearer (`HYPERMESH_GATEWAY_SERVICE_SECRET`, prefix `hm_gw_`) and
`X-Tenant-ID`, still against hypermesh-service:

- `GET /api/v1/hypermesh/gateway/tunnels`
- `GET /api/v1/hypermesh/gateway/tickets`
- `POST /api/v1/hypermesh/gateway/metrics` (byte counts and handshakes)
- `POST /api/v1/hypermesh/gateway/safety-flags`

**Host setup.** [auth-service](https://github.com/hyperme-sh/auth-service)
validates the host-setup Keycloak token through
`api.infrastructure.security.keycloak_jwt`, refuses a banned member with
`api.domain.operator.bans.ban_book().user_may_enter`, and mints a host-setup
tenant-session JWT (`mint_host_setup_session`, client id
`hypermesh-host-setup`) on `POST /host-setup/session`. The same ban check
runs on connect-session and enrollment. An active device ban makes
`device_may_take_lease`, `device_may_enroll`, and `device_may_schedule`
return false. Image and firmware actions stay on the host; this book records
posture verbs only.

**Catalog readiness and metrics.** When the edge sets
`CPEDGE_HYPERMESH_SERVICE_URL`, public readiness includes the hypermesh
catalog probe described above. Lease, host-selection, pricing-round,
heartbeat, and read-cache series are recorded through
`api.infrastructure.metrics` (`hypermesh_leases_total`,
`hypermesh_host_selection_total`, `hypermesh_pricing_rounds_total`,
`hypermesh_hosts_fresh`, `hypermesh_host_heartbeat_age_seconds`, and the
`hypermesh_read_cache_*` series). In the Spanopticon Compose layout,
hypermesh-service metrics are published on host port `9110` and
hypermesh-gateway on `9111`, both mapped to container port `9100`.

**Interactive clients.** The default Keycloak `azp` allow-list includes
`hypermesh-native` (visor and CLI) together with `controlplane-frontend`,
`controlplane-mobile`, `controlplane-device`, `controlplane-m2m`, and
`controlplane-api-key`. Interactive human tokens need an age-confirmation
timestamp. `controlplane-m2m` and tokens with `account_type=service` are
exempt. Remove `hypermesh-native` from `KEYCLOAK_ALLOWED_CLIENT_IDS` to
refuse that client.

**Other Spanopticon services on this library.** auth-service and
api-keys-service configure the shared async session
(`api.infrastructure.persistence.db_session`) and set the tenant GUC on their
own requests. auth-service publishes login and token events with
`install_tenant_event_publisher`. api-keys-service checks internal tokens and
portal-control allowlists through `api.common`. acl-service consumes the
shared event type constants (`USER_CREATED_V1`, `ACL_POLICY_UPDATED_V1`) and
the same publisher. The edge serves `api.app` as the aggregated control-plane
process and mounts this package's health and version routes.

## Develop and test

```sh
uv sync --frozen
TEST_DATABASE_URL='postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/postgres' \
  bash scripts/check-package.sh
```

Point `TEST_DATABASE_URL` at a disposable PostgreSQL server that can create
databases. The OIDC regression creates and drops a database of its own.
`scripts/check-package.sh` runs the suite from the source tree, from a fresh
wheel installed outside the checkout, and from a wheel rebuilt from the
source archive. The two wheel payloads must match. It also runs `tests_tools`
and exports the packaged `api` runtime contract.

PR CI compares the Storage record codec at the base and candidate revisions
using their own domain source. The comparison runs without site packages and
uses a file-backed provider double.

```sh
TEST_DATABASE_URL='postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/postgres' \
  bash scripts/check-package.sh --fixtures
```

`--fixtures` installs the verified wheels in
`tests_artifacts/dependencies/manifest.json` (built from the pinned git
revisions) and does not fetch those dependencies from git. That is the
pull-request lane.

These checks cover the Core package and its contracts. Consumers qualify their
own deployments with the published Core artifact.

Release channels and version tags are described in
[docs/releasing.md](docs/releasing.md). Compatibility rules for the shared
line are in [docs/release-policy.md](docs/release-policy.md).

## Release and versioning

The distribution version and exact dependency pins are in `pyproject.toml` and
`uv.lock`. Core builds its standalone Storage runtime from the package qualified
in CI. For stable versions, **Publish the qualified Core Storage version**
selects the retained image by tag and verifies the recorded digest before
publication. Read [the release instructions](docs/releasing.md) for the
qualification inputs, TEST channel and version rules.

## License

This package is licensed under [Apache-2.0](LICENSE). Dependencies keep their
own licenses.

## Tenant storage configuration

Storage configuration reads, provider selection and resets require an explicit
authenticated tenant. The repository filters that tenant even when the database
role can see other tenants. Provider changes lock the tenant row for the request
transaction; disabling or configuring one tenant cannot select a global default
or modify another tenant's provider. Reset writes cleared credentials as NULL.
Configuration payloads and credentials are not logged.

See [browser access and recovery](docs/features/browser-storage.md) for media
allocation, payload upload, observation and retirement through Plane.

## Private tenant object API

`/api/v1/storage/objects/{object_id}` stores opaque client-encrypted bytes.
Services use the gateway's signed API-key session with a canonical tenant ID,
a bounded five-minute lifetime and the exact operation scope. Verified s3rch-web
users can access their own records, objects and allocated media in the edge-bound
tenant. Vault and experiment records remain service-only. Agent JWTs are refused.
Tenant identity never comes from a query parameter, filename or caller header.

| Method | Required scope | Behavior |
| --- | --- | --- |
| PUT | `storage:objects:write` | Verify length and SHA-256, then conditionally create the whole object; 201 for new bytes, 204 for an identical retry. |
| HEAD | `storage:objects:read` | Return length and checksum ETag, or 404. |
| GET | `storage:objects:read` | Return bytes, with optional single byte range; invalid ranges return 416. A mismatched If-Range falls back to the complete object. |
| DELETE | `storage:objects:delete` | Idempotently remove the current object; return 204. |

The object ID is the lowercase SHA-256 of the ciphertext, not the plaintext or a
filename. It cannot be used to replace an existing ID with different bytes.
Uploads require `Content-Type: application/octet-stream` and an exact positive
`Content-Length`, at most 64 MiB. The API bounds upload processing to 120 seconds
and eight concurrent uploads per worker. It verifies the entire body in a
private temporary spool before sending it to storage; incomplete, oversized or
mismatched client bodies never reach the provider. Cancellation during a provider
write has an unknown commit outcome; retrying the same ID is safe. Temporary spools close on all exits.
There is no incomplete multipart object or upload session to clean up.

The backend is the tenant's explicitly selected AWS S3 or Azure Blob provider.
S3 requires all four bucket Public Access Block settings to be enabled and
readable by that provider credential. Azure requires an approved `*.blob.core.windows.net` HTTPS endpoint, disabled
redirects, and a
readable container policy with anonymous access disabled. Its existing tenant
connection string stays in Spanopticon; it is never a product-owned archive.
Azure uses a conditional single Block Blob upload with transport checksum
validation, bounded asynchronous reads and cancellation. No containers are
created by request handling. Missing configuration, unsupported providers and
unreadable privacy settings fail closed; global storage defaults are never used. Credentials and
provider paths stay inside Spanopticon. Responses are binary attachments with
`private, no-store` and `nosniff`; no public or signed download URL is issued.
The adapter uses [conditional checksum-bound PutObject](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/put_object.html)
and [single-range GetObject](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/get_object.html).
The Azure adapter uses the [asynchronous Blob client](https://learn.microsoft.com/en-us/python/api/azure-storage-blob/azure.storage.blob.aio.blobclient?view=azure-python).

A tenant token permits that service's storage operation, not an end user's
SociACL see/share grant. s3r.ch must check current object access and encrypt with
client-held keys before enabling its consumer. The storage service has no
client decryption keys and cannot establish whether an arbitrary upload was
properly encrypted. Delete does not recall downloaded copies or override bucket
version/backup retention. Re-uploading a deleted ID can restore only identical
bytes. Provider retention and aggregate tenant budgets remain deployment-owned;
this API supplies per-object/request bounds, not aggregate billing quotas.

The broader tenant storage work remains tracked by #36.

Tenant network administrators can use `GET /api/v1/storage/tenant`,
`POST /api/v1/storage/tenant/configure` and
`PATCH /api/v1/storage/tenant/{storage_id}/reset` with their signed network
session and matching `X-Tenant-ID`. Each call forwards the session to the
configured HTTPS `USER_SERVICE_URL` owner check; `USER_SERVICE_CA_FILE` may name
its trusted CA. No local role repair or substitute administrator is required.
The owner validates the current selection generation and network mapping and
checks current tenant-administrator authority, including inherited network-admin
authority and tenant-scoped actor bans. Unavailable, revoked or mismatched authority
fails closed. These requests bypass the HTTP cache.

The configuration body has the existing storage-settings shape, but its audit
actor and tenant always come from the verified session. This network-owner path
accepts public AWS regions/buckets and standard HTTPS public Azure account-key
connection strings only; custom Azure endpoints and development storage are
rejected. Azure connection strings must explicitly contain
`DefaultEndpointsProtocol=https`, `AccountName`, `AccountKey` and
`EndpointSuffix=core.windows.net`. Provider credentials remain masked in lists.
The older permission-based storage routes keep their existing contract.

## Tenant storage process

The runtime image carries `/opt/storage-schema` from the controlplane-db
version declared in `pyproject.toml`. Context preparation fetches its tag,
verifies the commit against the normal package lock, and copies the
storage migrations. It rejects links, duplicate or missing members, and
oversized content.

Deployment runs `/opt/storage/bin/python -I /opt/storage-schema/migrate.py`
with `--database-url-file`, `--schema` and `--runtime-role` using the distinct
restricted schema owner. The service itself uses the runtime role. Startup
does not apply migrations, create identities or provision provider credentials.
`/opt/storage-schema/source.json` records the selected source and digest; it
does not pin a running service channel.

`api.storage_app:app` is the storage-only ASGI entrypoint for Spanopticon. It
exposes `/health`, `/api/v1/storage/objects/{object_id}` and the tenant storage
administration routes. It does not start the historical monolith, seed roles,
start event workers, or expose its account/operator routes. Importing the package
still constructs the historical application for compatibility; only the selected
storage app's startup function runs.

The standalone process starts without `DATABASE_URL` or a request-wide
database session. Its `/health` endpoint reports process liveness. Plane,
registry and provider availability are checked by the operations that use them.
Provider settings come from Plane. Legacy version 2 registry bindings still
open their own restricted connections, and the compatibility application
still configures its own pool.

Service access uses the bounded API-key JWT. Browser storage uses the fixed
edge tenant with verified Keycloak claims. Administration selects the tenant
from the verified current owner. Conflicting or duplicate tenant headers
are refused. Host and query parameters cannot select tenant scope.

The existing API-key exchange secret and `USER_SERVICE_URL`/optional
`USER_SERVICE_CA_FILE` configure the authentication contracts described above.
The runtime needs the same private provider settings and outbound HTTPS access.
Deployment packaging, edge routing, tenant provisioning and quotas remain
separate work; adding this entrypoint does not activate a storage service.

The normal main package workflow prepares the storage image from its exact tested
wheel plus verified dependency wheels and a hashed public dependency lock. No Git
credential enters the build context. CI checks the non-root, read-only image
against its disposable job database and refuses anonymous storage access before
advancing `ghcr.io/hyperme-sh/controlplane-core/storage:latest`. A superseded source
revision cannot advance the channel. The image records source and wheel digests
for diagnostics; TEST and production consumers resolve `latest` to the matching
semver tag per [FyberLabs/infra AGENTS.md](https://github.com/FyberLabs/infra/blob/main/AGENTS.md). This publication
does not provision the tenant database role, provider, edge setting or service.

Audit log readers and writers use the same private directory from the pinned
API package. Reads validate tenant names and use no-follow file descriptors;
public `/tmp` globs are no longer used. This changes only temporary audit
storage, without migrating historical files or changing package versions.
Normal PR and main package checks use offline contracts; the PostgreSQL subject
projection cases remain in the central nightly core suite. The existing scoped
runtime-image smoke remains in its deployment workflow.

## Experiment control policy

`api.domain.experiments.control` defines bounded tenant experiment configuration,
per-metric sample/window thresholds, and conditional disable decisions. Its
signed payload builder produces the existing strict v1 OpenFeature consumer
shape; tenant identifiers and private guardrail policy stay outside the public
payload. The deployment-owned signer must use Ed25519.

`disable_regressed` reads through an injected authoritative store and queries a
trusted server/provider metrics source. That source must authenticate upstream
telemetry and deduplicate stable action IDs before returning an aggregate. Do
not expose aggregate submission to browser callers. Scope/window mismatches
refuse the update; missing or undersampled data does not disable an experiment.
A conditional-write conflict or an evaluation exceeding 30 seconds requires fresh
configuration and metric evaluation.
The controller can only disable; re-enabling requires an operator change.

`ExperimentStore` persists through the tenant's existing conditional provider
backend under a separate `tenant-experiments/v1` prefix. General cache/recovery/
fixture credentials cannot address that prefix. Initial creation requires an
absent record; updates require the preceding sequence and provider ETag. It
preserves the provider's atomic conflict handling and does not retry writes.

The private `GET`/`PUT /api/v1/storage/tenant/experiments/{audience}` API
requires a verified tenant session and a current `tenant.admin` check against the
user authority on every request. Configuration uses that tenant's existing private
provider; cache credentials cannot read or mutate it. Responses are private and
non-cacheable. PUT accepts at most 32 KiB of JSON: creation requires
`If-None-Match: *` and sequence 1; updates require `If-Match: "N"` and sequence
N+1. A competing update returns 412 and requires reading current configuration
before retrying. The path audience and body tenant must match the authenticated
scope. Provider failures return static errors without private diagnostics.

The API saves policy only; it does not publish signed flags or start a worker.
Authenticated telemetry collection, signing-key custody, portal configuration and
delivery remain tracked in #49. This changes no release routing and enables no
experiment by itself.

The dedicated `python -m api.experiment_publisher` process reads
`EXPERIMENT_TENANT_ID`, `EXPERIMENT_AUDIENCE` and a private PKCS8 Ed25519 PEM file at
`EXPERIMENT_SIGNING_KEY_FILE`. Provision a different signing key per tenant and
application; consumers pin that binding's public key. No HTTP caller supplies a
key, policy or signing callback. The publisher, guardrail and retention workers use
`PLANE_STORAGE_READ_TOKEN` over HTTPS to resolve the private provider for their
configured tenant on every pass. They do not open database sessions. The
publisher checks every 30 seconds with a 30-second
attempt deadline, and emits static failures without provider diagnostics.

A private `tenant-experiment-publications/v1` record allocates monotonic publication
sequences independently of operator policy sequences. Signed flags expire after
five minutes and renew with two minutes remaining. The publisher writes only the
public flag payload and detached signature to the tenant cache as
`experiments-v1-s3rch`, `experiments-v1-hypermesh` or `experiments-v1-portal`.
Existing record read credentials can retrieve that envelope; they cannot access
private policy, publication state or signing keys. Conditional writes prevent
older workers replacing newer signed cache data. Consumers must verify signatures,
audience, sequence and expiry before using it. Corrupt cache bytes are replaceable;
the cache never selects the authoritative publication sequence.

Policy edits and cache delivery are separate conditional operations. A concurrent
policy edit is picked up on the next successful publisher pass. Unavailable
storage leaves the last signed payload to expire, after which consumers use their
compiled control. Deployment key staging, consumer polling and the trusted metrics
worker are still required before activating experiments. Do not reset publication
state during restarts or key rotation: its monotonic counter must be preserved.

### Private media records

`/api/v1/storage/records/media/{name}` stores opaque private media grant metadata
with the existing bounded record and conditional-update contract. It requires
`storage:media:read`, `storage:media:write`, or `storage:media:delete` for the
corresponding method. General record credentials, including the public-feed
cache key, cannot access this namespace. Media credentials confer neither
object-byte access nor access to cache/recovery/fixture records. The cache-only
`/access` delegation endpoint refuses media records. These service scopes do not
replace application-level current reader grants or encryption.

### PostgreSQL media allocation adapter

`PostgresAllocationStore` consumes the additive storage-media schema owned by
controlplane-db. It preserves the original allocation on a same-scope retry,
serializes tenant quota decisions with the tenant row lock, and refuses any
object whose retirement has begun. Completed retirement stops charging allocation
quota while the object binding and allocation identifier remain permanent.

The adapter is not selected by runtime configuration yet. It creates no schema,
tenant, source binding, or credentials, and does not import the existing Blob
registry. Deployment must prepare/import the schema and coordinate the dedicated
media write/cleanup API before changing the issuer store. Provider deletion and
byte quota reclamation are separate consumers of the retirement state.

`RetirementRequestSigner` and `PostgresMediaRetirement` define a separate,
source-signed retirement command. The source must first verify the owner's
accepted deletion and its independent checkpoint. Storage fixes the trusted
issuer/tenant/source and key set, verifies the short-lived command, matches the
original allocation, and atomically moves it into retiring state. Retries retain
the same permanent command. Retiring objects still consume quota; this adapter
neither deletes provider bytes nor marks cleanup complete. No HTTP route or
runtime binding is enabled by these components.

### Media provider retirement

The dedicated `tenant-media/v1` Azure/S3 adapters replace the current payload
with a permanent empty marker when the storage coordinator determines that no
other live object references it. Create-only late uploads cannot overwrite that
marker. The adapter verifies the marker before reporting completion and refuses
hard deletion of this namespace. Generic object APIs remain separate.

These adapters are not activated or exposed by a route. Callers must authenticate
the source command and serialize references before using them. Removing current
payloads does not purge provider-retained versions, soft-deleted snapshots or
backups; those follow the declared retention policy. Never expire the current
retirement marker through a storage cleanup rule.

CI checks the Azure SDK against disposable Azurite, including a delayed block
commit, and checks S3 request/signing behavior with unit fixtures. The S3 fixture
does not qualify a live provider. The Azure behavior follows
[Put Blob](https://learn.microsoft.com/en-us/rest/api/storageservices/put-blob)
and [soft delete](https://learn.microsoft.com/en-us/azure/storage/blobs/soft-delete-blob-overview);
S3 create-only writes use [conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html).

`PostgresMediaObjects` coordinates the dedicated provider adapters with durable
references. A reference commits before uploading bytes; an unknown write result
keeps its cleanup target and quota. Writes then take the tenant lock again and
refuse retirement. Cleanup accepts only the command already stored in phase 1,
loads digests from protected metadata, preserves references shared with other
objects, confirms provider retirement, and commits reference removal plus phase 2
atomically. A repeated completed cleanup changes nothing. The object/allocation
binding remains permanent.

Ciphertext retains the product limits of eight objects and 64 MiB per owner,
256 MiB per tenant; wrap references are separately bounded to 128 per object
and 64 KiB each. Quota remains charged for failed uploads and pending cleanup.
This coordinator is not selected by runtime configuration and exposes no route.
It does not import existing Blob indexes or activate credentials.

Private allocation configuration version 2 adds `registryFile` to every issuer
binding. That owner-readable JSON has `version: 1`, the matching `tenant` and
`issuer`, `schema`, and an explicit `postgresql+psycopg` `databaseUrl`. It selects
the PostgreSQL media registry for other tenants. The edge-bound s3r.ch tenant
requires version 1 and uses the Plane recovery contract for all media metadata. Loading
configuration opens no connections and creates no state. Each registry connection
checks that its role cannot bypass tenant isolation or own the three required
media tables. Missing schemas, tenants or grants refuse operation; installation
and reconciliation of an existing allocation index must precede selection.

The private payload upload route is
`PUT /api/v1/storage/media/payloads/{object}/{ciphertext|wrap}/{sha256}`.
It requires the separate `storage:media:payload:write` permission,
`X-Media-Owner`, a bounded Content-Length, and opaque uncompressed bytes.
The durable PostgreSQL allocation must already belong to that owner and be
active. The registry binds the provider location and charges the immutable
reference before provider access; failed uploads remain charged and eligible
for the accepted deletion command's cleanup. Existing generic object and media
record permissions do not grant this route. This is a trusted service boundary;
the upstream protected source still authorizes owner operations.
No client cutover, credential staging, schema application or data import occurs.


The internal PostgreSQL media reader opens only an active allocated object's
recorded kind/digest at its immutable provider location. It copies at most the
declared bounded length into a temporary spool, verifies the complete digest,
and closes the spool on every exit. Provider acquisition shares the tenant
lock with retirement; retired objects and missing references refuse before
provider reads. The caller still checks current reader authority before
delivery. Previously acquired bytes cannot be recalled. The matching private GET route requires
`storage:media:payload:read`; legacy object/media-record scopes and the payload
write scope do not grant it. The request-scoped spool remains open only while the
response streams under the shared four-request and 120-second bound. This does
not switch consumers or activate credentials.


`GET /api/v1/storage/media/payloads/{object}/ciphertext` resolves the active
allocation's single immutable ciphertext reference as `{sha256, length}`.
It uses the payload-read scope and refuses retired objects, duplicate references
or changed provider locations. An allocated object without an uploaded reference
returns 404. The descriptor does not grant reader access or prove provider bytes;
the payload GET performs full verification. This enables consumers to replace
their legacy shared index without selecting a caller-supplied storage location.

`POST /api/v1/storage/media/observe` is a read-only tenant metadata boundary for
an independently provisioned `storage:media:observe` credential. Payload-read,
write, allocation and retirement permissions do not grant it; the observer scope
cannot invoke those operations. The bounded JSON request contains `object` and
up to eight distinct `{kind,digest}` references. Under the existing tenant lock,
it reads the object's issuer/owner, phase, permanent command, immutable provider
location, current references and charged owner/tenant totals. It releases that
lock before provider HEAD requests, then rechecks the registry snapshot and
refuses concurrent changes. This is not an atomic provider/registry snapshot.
It never repairs a location, changes references, releases
quota, or retires a payload. Unbound or changed locations refuse provider access.

Requested digests are tenant-scoped metadata queries, not proof of former object
membership. A reconciliation consumer must retain the pre-cleanup reference set
and provider location and match subsequent observations to that set. Missing,
present and permanent-retired provider metadata are distinct outcomes. Shared
references may legitimately retain a payload; an empty current reference list or
an HTTP cleanup success alone does not prove terminal cleanup. Snapshots of quota
can include unrelated activity and must not be treated as an isolated per-run
refund counter. No observer credential is provisioned or activated by this change.


Group allocation PostgreSQL configuration uses version 2 of
`STORAGE_GROUP_ALLOCATION_FILE`, adding a private `registryFile` to every
binding. The registry file has version 1, the same tenant and issuer, a schema,
and a `postgresql+psycopg` database URL. Version 1 issuer configurations retain
provider CAS behavior. Missing schema or tenant state is refused; runtime code
never installs tables or initializes a replacement registry. Group mutations
require READ COMMITTED and a restricted role with forced tenant RLS.

The independent group tables come from controlplane-db #50. CI covers original
allocation replay, permanent scope and retirement, concurrent source claims,
quota serialization and authorization-guard rollback. This change configures no
deployed provider or credentials and does not enable group wrap delivery.


Group wrap provider adapters accept only `tenant-group/v1/<tenant>/<group-hash>/wrap/<digest>`
keys and encrypted bodies of 1–65536 bytes. Media and generic object keys are
refused. Create-only uploads preserve permanent zero-byte retirement markers,
so a delayed upload cannot restore retired bytes. Provider namespace identity
excludes rotating credentials. The adapters are not exposed as public routes;
current protected group authority and durable reference accounting remain
required before wiring delivery.

Provider keys include the canonical group identifier hash. Identical encrypted
bytes in different groups occupy distinct objects, so a delayed retirement can
never erase another group's newly uploaded copy.

The durable group wrap store commits a bounded reference before provider writes
and retains quota after uncertain failures. Reads require an active allocation,
its permanent provider binding and the exact digest/length reference, then verify
the complete bytes before yielding them. Cleanup holds the same tenant lock,
uses group-specific provider keys and requires a previously stored retirement command.
Callers must authenticate current protected group authority before using this
internal adapter; it does not grant membership or expose a public delivery route.
The CI contracts use controlplane-db #51 and test recovery, provider changes and
isolated group cleanup without installing any deployed schema.


Private group wrap transport uses `/api/v1/storage/groups/wraps/<set>/<digest>`
with separate `storage:groups:wraps:read` and `storage:groups:wraps:write` service
scopes. Requests are admitted before database/provider setup and limited to four
concurrent operations, eight seconds and 64 KiB. Uploads require the allocated
owner; downloads return only verified bytes from the durable group store. The
calling ACL service must still enforce current member authority and its final
protected delivery commit. No browser receives these service credentials.


## Container publication preparation

PR and main CI qualify the real locked public dependency graph with a fresh home
and cache and no inherited credentials. The fixture lane independently checks
its exact recorded dependency bytes. Source, fresh-wheel and rebuilt-source
contracts remain internal build checks; service distribution uses GHCR containers,
not Actions package archives.

Main retains its existing storage-only image qualification and publishes that
same image to `ghcr.io/hyperme-sh/controlplane-core/storage:latest` plus the
immutable `sha-<commit>-<run-id>-<attempt>` retention tag. Image revisions and
hashes identify the checked bytes and are not deployment pins. Only a
current-main push advances `latest`.

This credential cleanup does not establish full publication clearance. Owner and
third-party notice preservation, retained source-content review and applicable
corresponding-source work remain follow-ups under
[FyberLabs/infra#993](https://github.com/FyberLabs/infra/issues/993). No repository
visibility, registry access or historical refs change. Integration/e2e remains
in scheduled nightly CI.

[Notice and history preparation](docs/public-distribution.md) describes the
installed legal-text checks, retained-content findings and remaining publication
limits. The storage image includes the owner and Python dependency notice bundle.

## Runtime distribution

Runtime builds do not download or bundle third-party source archives. Owner
LICENSE/NOTICE and dependency legal texts remain in the image. Source-bundle
records describe earlier builds only; no separate source container is introduced.

The inactive streaming wire-budget consumer (`api.streaming.wire.WireBudget`)
uses Plane over HTTPS via `HYPERMESH_PLANE_URL` or `PLANE_SERVICE_URL` with a dedicated
`PLANE_STORAGE_WIRE_TOKEN`. Its trusted controller
reserves and claims one allowance before installing a packet limit, and checks
current policy/expiry before renewing a short kernel gate. It exposes no browser
endpoint, provisions nothing and never refunds ambiguous or unused allowances.
TURN and MediaMTX must use the same Plane wire ledger across all regions.
This consumer does not itself police packets; Infra owns the separate namespace
packet-limit controller. Direct P2P traffic and disabled company seeding do not
use this path. Existing native room authority checks remain mandatory.

## Verify an Azure runtime release

The main-only **Publish the qualified runtime version to Azure** workflow
mirrors a published Core Storage `vX.Y.Z` tag from GHCR after verifying its
qualified digest. Supply the existing version tag. The workflow discovers the
successful main `package.yml` run for its exact revision.
The publisher records the attested manifest in its successful run summary.

Decode the base64 value labeled `ACR manifest base64` in that summary:

```sh
printf '%s' "$MANIFEST_BASE64" | base64 -d > runtime-release-manifest.json
gh attestation verify runtime-release-manifest.json --repo hyperme-sh/controlplane-core \
  --signer-workflow hyperme-sh/controlplane-core/.github/workflows/publish-azure-runtime.yml \
  --source-ref refs/heads/main
```

Confirm that the manifest's `test_run_id` names a successful `package.yml`
run for `source_sha`. For an authorized promotion, use
`docker buildx imagetools inspect IMAGE:vX.Y.Z --format '{{printf "%s" .Manifest.Digest}}'`
and repeat for `latest` in GHCR and ACR. Each result must equal the signed
manifest's `digest` for the promoted version.
Deploy and pull using the selected tag.

## Container image selection

CI reviews reachable Git source history. The standalone workflow that scanned
retained GHCR images on pull requests and main pushes has been retired.

Container builds and CI select images by version or channel tag. CI checks
Dockerfiles, Compose files, and workflow image declarations for digest selectors.
The container check compares the final image layers with the resolved base tag.
The recorded layer digests under `licenses/` describe historical builds.
