# Media registry

[HM-041](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md)
uses the [Plane recovery API](https://github.com/hyperme-sh/plane/pull/62)
for media metadata. Storage keeps ciphertext in the configured provider.
The issuer file selected by `STORAGE_MEDIA_ALLOCATION_FILE` must be version 1.
Version 2 and `registryFile` are rejected. Never downgrade a registry file
to select a different store. Keep existing version 2 deployments on their
prior build pending an authoritative Plane binding.

The tenant bound by `S3RCH_SPANOPTICON_TENANT_ID` uses Plane for allocation,
payload references, observation and source-signed retirement. Other version
1 tenants retain provider CAS allocation only. Payload and retirement routes
refuse unbound tenants. Plane failures never select a different registry.

Plane records quota before a provider write. Observation compares snapshots
around metadata reads. Retirement requires a verified source command before
provider cleanup. Plane retains the command and decides which references
need retirement. No deployment, tenant or provider is enabled by this change.
