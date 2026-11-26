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
