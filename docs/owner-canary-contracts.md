# Storage and embedded archive rollout contracts

Core #105 supplies inactive owner checks. Production billing stays disabled.
No deployment binding, synthetic tenant, credential, scheduler, rollout threshold,
or production promotion is created by this package.

## Storage

`api.storage.canary` checks a declared synthetic tenant and one bounded record in
the `fixtures` namespace. The run descriptor expires within five minutes. The
enabling deployment must persist its nonsecret descriptor before the first write,
serialize access to that run ID, and register independent cleanup before enabling
either target. Credentials remain in managed private inputs, never in the
descriptor.

Both targets default disabled. Enabling requires private, deployment-owned routes
that reliably select baseline and candidate builds, separate scoped credentials,
and the expected source revisions. `/version` uses the existing service build
metadata; it is a diagnostic cross-check, not an authentication mechanism. A
load-balanced route that cannot select a build is not a valid binding. Revisions
identify the checked binaries; they do not pin running services to image tags.

The probe refuses unauthenticated reads, creates through baseline, reads and
updates through candidate, then reads through baseline and refuses stale writes
and deletes. Each operation checks target identity and run expiry. Cleanup uses
only the exact run bytes and a conditional revision; it also works after expiry.
Conflicting bytes, unknown revisions, transport errors and cleanup failures remain
failures. The owning scheduler must retain the descriptor and retry independent
cleanup after interruption; expiration alone does not delete a record.

The PR codec check runs baseline and candidate source against one persistent file
provider double in separate processes. It checks both-direction reads, writes,
rollback and stale revisions. It requires identical dependency metadata; a changed
graph needs separate environments. This is an offline codec contract, not a claim
that deployed routes or a storage provider have been qualified.

## Embedded archive relay

`queue_status` reads only the owner's outbox and declared tenant. It reports pending
count and oldest age using the database clock, refuses invalid/future timestamps,
and represents an empty queue with a null age. No payloads or receiver database
credentials are returned or requested. Thresholds and telemetry bindings remain
with the deployment owner.

`nightly/test_tenant_outbox.py` in this package exercises the locked Core and
Events packages against a private disposable PostgreSQL fixture supplied through
`CORE_OUTBOX_FIXTURE_SCRIPT` and `CORE_OUTBOX_FIXTURE_DIR` (cryptographic and
internal fixtures are not stored in this public repository). Existing cases cover
business commit, rollback, insert failure and stable operation retries. The
archive case commits an inbox entry, loses the acknowledgement, loads the previous
Core wheel in a fresh process and retries the same event ID without duplicating the
inbox. Queue age and empty-queue recovery are asserted. Neither this repository's
package CI nor Spanopticon's integration suites run that module today. Nightly
scheduling for this fixture-based contract check is intended to belong in
controlplane-core, not Spanopticon integration lanes; the private disposable
fixture is intended to remain Infra-owned.

The transport is a callback double and receiver/owner use separate transactions in
one disposable schema. This case does not qualify HTTP authentication, production
receiver isolation, or two deployed service versions. A scheduled job is expected
to build the exact candidate first-parent wheel and require identical dependency
graphs for the baseline resume check. The baseline/current codec and archive restart
checks remain isolated checks. Host services retain ownership of their own archive
adapters; live version-window and receiver routing qualification remains a separate
deployment concern. Do not dispatch shared validation manually.
