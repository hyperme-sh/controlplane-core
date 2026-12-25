# Browser storage and forum recovery

Part of the [roadmap](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md)
and hyperme-sh/spanopticon#245. Use the same-origin edge paths below. Edge strips
caller tenant headers and forwards one X-Tenant-ID from S3RCH_SPANOPTICON_TENANT_ID.
Storage requires the same configured value. It checks the RS256 Keycloak signature
at KEYCLOAK_ISSUER, issuer, audience and authorized party s3rch-web, Bearer type,
subject, expiration, issue time and signed SEA principal and currentKey. Browser
query parameters are refused. No browser API keys, agent JWTs or provider secrets.

All paths are relative to /api/v1/storage/. Browser scopes are space separated.
The wire formats and conditional record updates remain as in the README.

| Path | Method | Required scope |
| --- | --- | --- |
| objects/{sha256} | GET, HEAD or PUT | storage:objects:read or storage:objects:write |
| records/{cache or recovery}/{name} | GET or PUT | storage:records:read or storage:records:write |
| records/media/{name} | GET or PUT | storage:media:read or storage:media:write |
| allocations/issue | POST | storage:allocations:issue |
| media/payloads/{object}/{kind}/{digest} | GET or PUT | storage:media:payload:read or storage:media:payload:write |
| media/payloads/{object}/ciphertext | GET | storage:media:payload:read |
| media/observe | POST | storage:media:observe |
| media/retire | POST | storage:media:retire |

Browser objects and records use a separate per-principal namespace. A digest
or name is never permission. The media object embeds the signed principal.
X-Media-Owner on upload must match it. Allocation and retirement still require
their existing protected-source signatures. Observations check membership
before looking up provider metadata. Vault operations remain mediated by ACL
with service-only Storage scopes. Browser deletes, experiments and group
management are outside this interface.

## Offload and recovery

Encrypt on the client. Keep media local and sync via Gun caches first. For
durable offload use the signed allocation flow, PUT ciphertext and wraps,
then retain the encrypted retrieval metadata. When caches miss, GET the
owner's allocated payload by object and digest. Storage verifies the content
against the Plane reference before returning it. Decrypt only on the client.

The tenant administrator selects one active private azure_blob container or
S3 bucket via the existing Storage provider configuration. The active settings
come from Plane with PLANE_STORAGE_READ_TOKEN. Private container and bucket
checks apply to recovery. Provider location binds on first reference. Changing
location requires reconciliation and never silently redirects existing reads.

Land hyperme-sh/plane#62 before enabling this tenant. Use an HTTPS origin in
PLANE_STORAGE_URL for provider settings and recovery if HYPERMESH_PLANE_URL
uses HTTP. The dedicated setting takes precedence and never falls back after
a failed request. Configure a distinct PLANE_STORAGE_MEDIA_TOKEN in Storage. Use STORAGE_MEDIA_ALLOCATION_FILE
version 1 for this tenant with matching Plane tenant, issuer and source IDs.
The edge-bound tenant's media operations use the Plane recovery API for both
service and browser sessions. No registry file or direct database access is
required for those operations. Plane reserves quota before provider writes,
fences final shared references before permanent retirement and records completion
after provider confirmation. Retry with the same command after interruption.

Object and record PUTs also need the private Plane Storage credential. After
checking bytes and preconditions, Storage reserves capacity in Plane before
the provider write. The dedicated browser budget is 512 slots and 64 MiB per
owner and 2048 slots and 256 MiB per tenant. Each conditional record revision
consumes a new slot, including envelope bytes. An interrupted write stays
charged. Retrying the same object or record precondition reserves at most the
largest attempt. A full budget refuses new writes with 403.

Browser requests are admitted before provider configuration or cloud calls.
Each worker allows two active requests per signed principal and sixteen total,
with a 120-second deadline covering streaming. A saturated worker responds
429 with Retry-After. A disconnect or timeout releases the slot.
