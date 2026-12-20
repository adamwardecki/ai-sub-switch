# AI subscription switcher

Automatically discover quota-blocked Claude chats in local Conductor workspaces,
switch to an enrolled subscription with capacity, and retry the unfinished turn.
The background service starts at login and keeps its recovery queue across restarts.

Recovery uses Conductor's native UI. **The Mac must be unlocked and Conductor
must be foregrounded for account switching and Retry.** Observation continues
while recovery waits. The runner may navigate between blocked chats while
Conductor is foregrounded. Use `aisub pause` when you want to work without
recovery navigating the app.

## Install and setup

Requires macOS, Python 3.12 or later, and Conductor. UI recovery has been verified
on Conductor 0.100.0. The runner also accepts the previously tested 0.96.0.
Other app versions stop with an explicit compatibility message.

Install a release wheel with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install /path/to/ai_sub_switch-0.1.0-py3-none-any.whl
aisub setup --no-start
```

The Python package includes the account backend. UI control is provided by a separately signed native helper. No separate
`claude-swap` installation is needed. Python/uv installation is still a prerequisite.
To build a wheel from this checkout, use `uv build --no-sources` and install the
wheel from `dist/` into a stable tool environment before enabling the service.

If you already have enrolled subscriptions, setup imports them and preserves your
existing account order and model mappings. Otherwise, sign in to the first account
through Claude Code's normal login, then save it:

```sh
aisub accounts add --name Personal
```

Sign in to the second account through Claude Code, then:

```sh
aisub accounts add --name Work
aisub setup
```

Finish or pause other Claude work before changing the shared login during enrollment.
Setup asks once whether to enable automatic recovery at login. Use `setup --yes`
to enable it explicitly without a prompt, or `setup --no-start` to import accounts
only. Run setup again after adding accounts to restart the service with the updated
configuration.
Accounts with the same email in different organizations remain separate; setup
records their organization identities alongside the email.

`aisub accounts list` shows each configured subscription with its id, alias,
provider and whether it is enabled. A `*` and `(active)` mark the active Claude
account. Switch the shared Claude login with `aisub switch ACCOUNT`, where `ACCOUNT`
is an account id or an alias (aliases match without regard to case; an id wins over
an alias). It exits 2 for an unknown, ambiguous, Codex or disabled account, and 3
when the recovery monitor or another switch holds the login. In the menu bar, click
a Claude account's row to switch; rename aliases in Settings.

### Signed native helper

Python needs **no Accessibility permission**. Remove any shared Python interpreter
entry you previously added to System Settings → Privacy & Security → Accessibility.
Authorize only **AI Subscription Switcher Helper**.

For a local build, install Xcode command-line tools and select your signing
certificate with `security find-identity -v -p codesigning`, then:

```sh
python3 scripts/build-helper.py --identity YOUR_CERTIFICATE_FINGERPRINT
aisub helper install "dist/AI Subscription Switcher Helper.app"
aisub helper authorize
aisub setup
```

The helper installs into `~/Applications` and runs as a separate per-user LaunchAgent.
Enable it in macOS Accessibility settings when prompted. Check the actual process:

```sh
aisub helper status
aisub doctor
```

`aisub helper stop/start` controls the helper; `helper uninstall` removes its
LaunchAgent but retains the signed app and retry-intent ledger. Service start also
starts an installed helper. Local Apple Development signing is supported; a public
release should use Developer ID signing and notarization. This local build is not
notarized. Build the app for each supported architecture separately.

The helper accepts only status, permission requests, same-chat quota Retry and
transcript handoff to a new chat of the other provider.
It checks the source turn against Conductor's database, validates Conductor's
signature and foreground state, and derives the Retry target itself. Its private
socket allows same-user callers; it is not an authentication boundary between
programs running under your account. No arbitrary scripts, text, selectors,
coordinates or target apps are accepted. Hardened runtime is enabled without
exception entitlements. The helper cannot grant itself macOS permission.

## Everyday use

```sh
aisub status
aisub pause
aisub resume
aisub service status
aisub service stop
aisub service start
aisub service restart
aisub service uninstall
```

The service automatically discovers eligible chats across local workspaces.
Its first run establishes an observation baseline, so old quota failures are
ignored. New chats need no enrollment or copied UUID. Restarting retains the baseline.
The default service keeps the same Claude model and effort when switching accounts.

All detected failures are queued before switching the shared login. Other queued
chats can then use the selected account. Recovery waits while other Conductor
Claude work is active. The login is shared with Claude tools outside Conductor,
whose activity this runner does not fully detect. Unexpected login changes mark
queued work for inspection. Avoid running another automatic account switcher alongside
this service.

Claude capacity readings may be up to five minutes old, matching the bundled
backend's normal cache policy. Older or unavailable readings cannot authorize a
switch. A cached reading from before a chat's quota failure cannot establish that
the failed account has recovered.

Recovery checks that the source turn and model are still current before retrying.
An uncertain submission is retained for inspection and never automatically resent.
Repeated attempts are capped at three per chat in five minutes. UI checks cannot
eliminate every race with simultaneous user actions. Rows in `preparing`, `retrying`,
`submitting` or `attention` require inspecting the chat before continuing manually.
An old preparation or attention row no longer blocks a new, independently submitted
turn. Unconfirmed submissions remain protected against automatic resubmission.
`verified` means Conductor recorded the retry or continuation, not that the task completed.

Configuration lives at `~/.config/ai-sub-switch/config.toml`. Edit account order,
enabled flags and model mappings there, then restart the service. State and rotated
logs live in `~/Library/Application Support/ai-sub-switch/`. Uninstalling the service
retains state and enrolled credentials. `aisub status --json` provides machine-readable
status, including the latest heartbeat and per-chat waiting reasons.

## Diagnostics

Observe all eligible chats once without switching or clicking:

```sh
aisub run --once
```

Run foreground automatic recovery with `aisub run --live`. To observe a particular
chat, use `aisub run --session CHAT_UUID`. Add `--include-current` on the first
observation with a fresh state file to include failures from the last eight hours.
An established baseline is retained on subsequent runs.

The native helper clicks Retry in the same Claude chat after an account switch,
and, with `handoff = true`, hands a blocked chat to a new chat of the other
provider (Claude to Codex, or Codex to Claude) with the source transcript
attached. There is no Python UI automation fallback. `launch-agent --session
CHAT_UUID` remains a diagnostic plist generator.

## Verification

The previous Python UI adapter passed a live same-chat recovery on Conductor
0.100.0. That evidence does not establish that the new native helper's click path
works. The helper has automated protocol/source/intent tests and has been built,
certificate-signed, installed and queried through its own launchd process. Live
native Retry remains unverified until permission is granted and an eligible chat
is available. `verified` queue rows indicate Conductor recorded a retry, not task
completion.

## Development

```sh
uv run --locked pytest -q
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv build
swift test --package-path native/helper
```

## License

[MIT](LICENSE). This is an independent project and is not affiliated with
Conductor, Anthropic, or OpenAI.

### Held failures and stale attention

The monitor automatically clears unsent `attention` and `preparing` records when
the source chat is no longer quota-blocked or has moved to a different turn.
Unconfirmed `retrying` and `submitting` records are retained until a receipt proves
what happened; cleanup never makes them eligible for another automatic send.

To explicitly recheck a current failure held after a login change:

```sh
aisub recheck --session CHAT_UUID
```

This queues a request for that exact turn. The monitor revalidates it and normal
account, pause, foreground and helper checks still apply. The command neither
clicks Retry itself nor resets the helper's durable duplicate protection.
