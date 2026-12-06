# Confirmed Admin property actions — source only

This is the first write slice, not the final assistant capability limit. Both
`internal_assistant_enabled` and the separate `internal_assistant_actions_enabled`
gate default to false. No paid model, provider, worker, feature flag or live
database is activated by this source. Read-chat behavior and its seven tools
remain unchanged; the model has no execute tool.

The new unapplied Alembic revision `f8b2d4e6a109` follows
`f7a9c3e2d114`. It adds one private journal, taking the prepared public schema
from 108 to 109 tables, including `alembic_version`. This is not a claim about
the currently deployed schema or an applied migration. Existing recovery and
publication gates still apply. RLS is enabled with no public/client policy;
PUBLIC, anon, authenticated and service_role grants are revoked. The existing
server database owner is the intended caller, as with the preceding private
assignment journal. No database role or credential is provisioned.

## First executable business scope

- `listing.create_draft`: create a private draft with bounded core property
  facts. It does not publish, upload media or generate a share image.
- `listing.edit`: modify bounded core facts through the existing direct-edit
  stage. A rejected listing returns to pending approval; changed location
  clears its public coordinate projection for the existing review flow.
  A stale share image is cleared; regeneration is not dispatched.
- `listing.archive`: the site's existing DELETE semantics: soft archive and
  invalidate room-tour bindings, retaining property identity and history.

Only an authenticated, active, email-verified current Admin may use this first
slice. Existing owner, realtor and buyer routes/capabilities are preserved.
Their assistant write adapters remain to be mapped explicitly to those
ordinary permissions, rather than granting a general write tool.

## Concrete API boundary

All endpoints are POSTs under `/internal/assistant/actions/`, use the existing
bounded body collector/private response route, require the exact allowed
Origin and actual-session `X-Internal-Assistant-CSRF`, and share the existing
two held worker slots and absolute cancellation/SQL budget. No new public
origin, CORS permission, executor, model or transport is added.

1. `preview`: send a fresh UUID `request_id`, finite `action`, existing
   `target_id` for edit/archive, and a bounded `payload`. Money is a decimal
   string. The server validates and normalizes the payload, locks the current
   account/target, and durably stores the exact preview for ten minutes.
2. Display the before/after fields and declared side effects as escaped plain
   text. A human must explicitly confirm the displayed operation. A future
   UI must retire this preview on identity/session/target changes, prevent
   model-triggered confirmation and show pending/uncertain outcomes honestly.
   That UI and natural-language preview adapter are not implemented here.
3. `execute`: send only `request_id`, issued `preview_id`, issued
   `preview_sha256`, literal JSON `confirmed: true`, and the exact displayed
   confirmation phrase. Caller/model payload, owner, role or status overrides
   are refused. There is no permanently deleting action.
4. `status`: send the same `request_id` as the same current authenticated Admin
   to recover a retained outcome, including after reauthentication. A delayed/disconnected response is not proof
   of failure; never replace an uncertain request with a fresh request UUID.

The durable key is actor + request UUID, which survives reauthentication. The
issued preview separately binds SHA256 of the actual authenticated token.
The raw token, JWT secret and CSRF token are never journal data. This
uses existing token validity semantics, not a newly revocable login-session
system. Reauthentication with a different token cannot execute the old preview.
Cross-session owner audit/recovery UI remains future work; status already
retrieves the same actor's outcome without creating a duplicate request.

An advisory transaction lock and unique key serialize identical requests. A
different intent with the same key is refused. Repeated confirmation returns
the immutable terminal result and does not execute again. Each confirmation
locks and rechecks the actual current Admin account, validates the immutable
preview binding, verifies expiry against the database clock after target
locks, and compares all property business fields plus location-review and
pending-edit snapshots. Public view counts alone do not stale a preview.

The domain write, ListingEvent, ActivityLog and terminal journal result commit
together. Cancellation before commit rolls them back. A commit already in
flight may succeed even if the HTTP waiter leaves; durable status/retry is
therefore required. No external side effect, email or image request is made;
there is no outbound work to enqueue in this slice. Future delivery must add
an atomic outbox and explicit previewed destinations rather than sending from
inside the transaction. Terminal journal rows and bindings cannot be updated
or deleted; downgrade refuses to remove populated history.

## Remaining full capability roadmap

This work does not waive the owner's requested full Admin business actions:
property uploads/media/agreement review, ordinary create-and-publish/status
review workflows, full supported property fields, settings with exact scope
and rollback previews, assignments, communications and other business tools.
Each needs its actual domain authorization and side-effect/outbox contract.
The assistant should propose ordinary supported actions, never arbitrary SQL,
code, network destinations, secret reads or self-granted roles. Destructive
and outbound actions need a distinct human confirmation step. Non-Admin
capabilities must match their existing ownership, assignment and moderation
boundaries; Admin should ultimately cover all authorized business functions.

The 24 new test definitions remain UNRUN. They cover owned PostgreSQL/JWT
transaction behavior, durable/concurrent replay, target/session/role changes,
confirmation/CSRF, rollback, expiry, private-table protections and finite
inputs. A reviewed isolated hosted lane must execute them and independently
verify migration/catalog/security/resource/cleanup behavior before any rollout.
