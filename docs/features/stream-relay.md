# Private relay ledger

[HM-041](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md)
uses [Plane reservations](https://github.com/hyperme-sh/plane/blob/main/docs/features/stream-reservations.md).
Stop any legacy relay before switching. Private config version 2 removes
`database` and `schema`. Supply the private HTTPS origin via
`PLANE_STORAGE_URL`, `HYPERMESH_PLANE_URL` or `PLANE_SERVICE_URL` in that order
and a dedicated `PLANE_STORAGE_STREAM_TOKEN`. Plane must bind the same tenant
and already have an enabled policy with the configured generation.

The [relay](../private-stream-relay.md) waits 1.1 seconds after acquisition,
polls and closes old sessions before listening. Admission never retries an
uncertain consume. Policy loss stops the controller and the independent
one-second media watchdog remains mandatory. Keep provisioning disabled.

On an acquisition denial (403), the relay asks Plane for cleanup-only
ownership. Plane requires a disabled policy or tenant and no live lease.
After the watchdog delay the relay closes returned rows and exits without
starting media or admission.
Cleanup ownership cannot renew. Close at most three rows per lease, then
wait for expiry and reacquire a fresh snapshot if needed. A full ledger
can take eight leases. Stop on lost ownership, reactivation or no progress.
