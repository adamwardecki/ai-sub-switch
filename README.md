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
aisub setup
```

The package includes the account backend and macOS bindings. No separate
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
configuration. `aisub accounts list` shows enrolled subscriptions.
Accounts with the same email in different organizations remain separate; setup
records their organization identities alongside the email.

Grant macOS Accessibility access to the installed runner as needed. `aisub doctor`
shows whether its process has permission and which Conductor version is installed.
A Terminal-launched process and a launchd process may need separate permission
verification. Both `aisub status` and `aisub doctor` show the background runner's
permission from its latest heartbeat, separately from the invoking process. When
denied, they print the Python executable to add in System Settings → Privacy &
Security → Accessibility. The service reports missing permission as a waiting condition.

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

The default all-chat runner uses Claude subscriptions. `run --cross-provider --live`
explicitly enables configured provider/model handoffs, including the existing Codex
fallback. The scoped `run --session` command retains its configured fallback behavior.
`launch-agent --session CHAT_UUID` still prints a diagnostic plist.

## Live verification

Conductor 0.100.0 passed a disposable Claude-to-Codex handoff and a
lock-to-unlock Claude-to-Claude test. In the latter, the Terminal runner
queued the quota-blocked turn, waited for unlock, switched from Claude A to
Claude B, and retried once in the original chat. Claude completed on the
new account. Native handoffs require Accessibility permission and Conductor
in the foreground.

Add `--live` to the scoped `run --session CHAT_UUID` command to enable
recovery for that chat. Without it, the runner reports its choice.

To verify the automated click against a disposable, currently quota-blocked
Claude chat, activate a Claude account with capacity, then run:

```sh
uv run --locked --extra macos aisub --config examples/config.toml \
  test-handoff --same-thread --session CHAT_UUID
```

This probe uses the current Claude login and reports whether Conductor recorded
a replay in the original chat.

For the full lock/unlock test, start with a currently quota-blocked disposable
Claude chat on the exhausted account. Wait for other Claude work to settle:

```sh
uv run --locked --extra macos aisub --config examples/config.toml \
  --state .context/unlock-test.sqlite --cswap /absolute/path/to/cswap \
  run --session CHAT_UUID --include-current --live --unlock-test
```

Once the runner reports that the turn is queued, bring Conductor forward,
lock macOS for at least five seconds, then unlock. It waits for a confirmed lock
and unlock, switches to another Claude account, and retries at most once.
Use a fresh state path for a new disposable test. This mode has a three-minute
time limit and only accepts the designated disposable chat.

The runner currently recognizes Claude quota events. It can check Codex
subscription capacity for a fallback, but does not classify Codex quota
failures as recovery triggers. An unsupported model label or changed UI
control stops recovery for inspection.

The new all-chat service has automated lifecycle and recovery tests and a read-only
installed-wheel discovery check. Live account switching from launchd has not yet
been reverified; the live results above apply to the existing Terminal runner.

## Development

```sh
uv run --locked pytest -q
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv build
```

## License

[MIT](LICENSE). This is an independent project and is not affiliated with
Conductor, Anthropic, or OpenAI.
