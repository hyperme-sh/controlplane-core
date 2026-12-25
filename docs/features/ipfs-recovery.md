# Optional tenant IPFS block recovery

Part of [the roadmap](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md)
and hyperme-sh/controlplane-core#176. Keep forum media offline and in Gun first.
The Storage recovery worker can additionally open
`async with ipfs_offload(authenticated_tenant) as blocks` from
`api.infrastructure.externals.tenant_object_ipfs`. This is an owner-side
TenantObjects adapter. It introduces no public route or automatic forwarding.
When STORAGE_IPFS_TENANT_ID is absent it yields None. Existing private Azure Blob
and S3 storage remain independent.

Run one writer process per dedicated private Kubo repository. Give only that
worker pin mutation rights. Configure the canonical tenant UUID in
STORAGE_IPFS_TENANT_ID, a private HTTPS origin in STORAGE_IPFS_URL and its
bearer credential in STORAGE_IPFS_TOKEN via owner secret configuration.
Restrict network access to this origin. A dedicated node and single writer
are required for tenant isolation and pin accounting. The worker serializes
mutations and caps direct pins at 1024. Limit the repository's disk allocation
and run Kubo garbage collection for unpinned blocks.

Pass only already encrypted media blocks, never plaintext, records, keys or
whole manifests. The calling worker must authorize ownership before operations
and delete only after the last consumer releases a block. The service cannot
infer encryption from opaque bytes. Use put with the lowercase SHA-256 hex ID
and 1 to 1048576 bytes. This yields the same raw CIDv1 as the browser Kubo
client. For a client-originated block supply its verified bytes to put for
a local direct pin. Read with head/read using that ID. Only directly pinned
blocks are eligible. Delete removes the direct pin, without promising network
erasure. A timeout can be retried with the same ID. The browser retains its
own direct Kubo connection and never receives the storage endpoint or token.
