# Plane-backed group wraps

For [HM-041](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md),
version 3 of `STORAGE_GROUP_ALLOCATION_FILE` uses the version 1 binding fields
and forbids `registryFile`. It selects [Plane recovery](https://github.com/hyperme-sh/plane/pull/62)
for signed allocations and service-only wrap reads and writes. Configure
the private HTTPS Plane origin and dedicated `PLANE_STORAGE_MEDIA_TOKEN`.
The tenant, issuer and protected source must match Plane's recovery domain.
Do not switch a live binding until Plane holds authoritative allocations,
references and provider locations and direct writers are disabled.

Storage verifies the original source proof and the returned grant binding.
A write charges the reference before uploading bytes. A read checks the
provider, size and digest before returning bytes. Both recheck active state
after provider access. Equal bytes in distinct sets have separate keys under
[the retirement contract](https://github.com/hyperme-sh/plane/pull/72).
A failure never selects another registry. No browser permission, public
retirement endpoint or deployed configuration changes here. Version 1
retains provider-only allocation and cannot serve wraps. Version 2 is
rejected before any registry file is read. A deployment still using version
2 must remain on its previous build until the Plane prerequisites above
are met and its configuration is replaced.
