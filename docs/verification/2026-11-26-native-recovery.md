# Native recovery acceptance check — November 26

## Verified against the installed service

- Certificate-signed native helper runs independently under launchd, with Accessibility allowed.
- Helper stop/start changes its PID and preserves the Accessibility grant and durable state.
- Helper status reports foreground Conductor accurately; a post-restart observation reported `front_conductor: false` while it was not foregrounded. This observation alone is not a live recovery-gating test.
- A request to prepare Retry for the current non-quota-blocked Impeccable turn was rejected with `Source is not a confirmed Claude subscription failure`. No submit request was made.
- Updated Python wheel installed; service restarted with the existing SQLite queue intact.
- The service itself changed both old attention records to `cancelled` with reason `The source turn is no longer blocked`. Human status now displays no stale attention warnings.
- Existing verified and cancelled history was preserved.

## Implemented regression coverage

Attention/preparing cleanup without another quota failure, exact-turn recheck, stale recheck rejection, recheck refusal for preparing/retrying/submitting states, and preservation of uncertain submissions even after the chat moves on. Existing tests cover multi-chat batching, locked/foreground/busy/pause waits, attempt budgets and restart receipt reconciliation. 80 Python tests pass.

## Still unverified live

Both enrolled accounts reported ready, neither of the two original chats remained quota-blocked, and other Claude work was active. Consequently no real account rotation or native Retry click was attempted. No quota was fabricated and no real Conductor event data was modified.

Next acceptance event needs a naturally exhausted current account and a ready alternative, a new eligible Claude quota failure, idle unrelated Claude work, an unlocked desktop and foreground Conductor. Confirm one account switch, one same-chat retry receipt, unchanged model/effort and successful assistant output. Restart afterwards and verify no duplicate send. Lock/background recovery deferral remains covered by simulations, not by a new live blocked-chat run.

## Rechecking a held failure

`aisub recheck --session UUID` records the exact current blocked turn for the monitor to revalidate. It does not click or activate accounts directly and cannot reset unfinished/uncertain submissions. Original account attribution, native helper intent protection, pauses and normal selection rules remain intact.

## Foreground-check regression — November 27

The running helper reported Conductor not foregrounded while `lsappinfo` and an
independent fresh AppKit process both identified Conductor and validated its code
signature. Desktop reads were happening on the IPC worker, which has no AppKit
run loop. The helper now initializes NSWorkspace on the main thread and marshals
foreground/session-state reads to that thread. A Swift regression checks the
thread boundary. A live Conductor → Finder → Conductor sequence then reported
true → false → true from the same long-running helper process.

Helper replacement also exceeded the original eight-second startup deadline and
rolled back. The readiness window is now thirty seconds, with a regression for a
twenty-second LaunchServices delay. The new signed binary was installed and its
hash verified against the build artifact. Python checks: 81 pass; Swift: 5 pass.

The newly observed `Posthog Observability Enable` failure was queued automatically
while claude-a was exhausted and claude-b ready. The stale foreground check delayed
recovery. Before a helper Retry was dispatched, a new user turn appeared and the
chat became working; the helper refused the obsolete source. Its intent ledger
contains no retry for this chat. This is evidence of the source-change guard, not
a successful automatic rotation or Retry. Full positive native recovery remains
unverified.

## Misleading unlock status and identity timeout — November 27

The 08:27 UTC monitor snapshot labeled completed/cancelled history as waiting
for unlock. A failed helper status request was also treated as a locked desktop.
The coordinator now checks whether recovery is pending before reporting a wait,
and reports the helper error when desktop state cannot be read. Monitor health
captures helper errors from the scan as well as its initial health check.

A later genuine failure in `Posthog Observability Enable` reached preparation,
then entered attention at 08:29:50 UTC when `cswap status --json` exceeded its
30-second deadline. The native intent ledger was empty: no Retry was submitted.
The pinned backend's status implementation reads local login metadata and then
fetches usage, even though identity checks do not need usage. Bundled-backend
identity checks now read the same local configuration and enrollment metadata,
using the pinned backend's path resolution, without fetching usage or accessing
credentials. They require a unique email/organization identity and reject
missing, malformed, unmanaged and API-key records. Explicit external backend
paths retain their JSON status contract. Quota selection still requires fresh
usage data and switching still uses the backend's switch command.

Regression tests reproduced the network timeout before the change. All 96
Python tests now pass; Ruff and whitespace checks pass. The live local identity
read took 22 ms. Three helper reads reported unlocked and Accessibility allowed.
The updated wheel was installed and the existing launchd service restarted;
the exact held turn was queued using `aisub recheck`. Positive native recovery
remains unverified until a Conductor Retry receipt and successful continuation
are observed.

At 08:35:08 UTC the installed service completed its scan of 60 eligible chats.
Completed history no longer showed unlock warnings. The rechecked turn remained
pending with `Waiting for Conductor to be the foreground app`. An independent
`lsappinfo` foreground query identified Dia (`company.thebrowser.dia`), agreeing
with the helper. No permissions change or helper rebuild was needed for this
update. Source/tests/scripts format checks pass; a repository-wide format check
also flags pre-existing Python snippets in the November 18 plan (left unchanged).
