# Frozen macOS bundle feasibility

The build targets macOS 15 and creates a menu bar app with a nested Python
engine and signed Swift helper under `Contents/Helpers`. On macOS 26.3 arm64,
both an ad-hoc build and an Apple Development certificate build launched the
frozen engine and helper from a copied, read-only app. The menu reads
configured accounts and recovery status from the bundled engine. Settings supports reviewing the current Claude login, importing accounts,
and switching a configured login when the recovery monitor is stopped.
The command-line probes remain available for packaging checks.

## Build and exercise the bundle

Use Python 3.12 on the same CPU architecture as the target. The workflow maps
`macos-15` to arm64 and `macos-15-intel` to x86_64 and checks `uname -m`
before building. [GitHub-hosted runner architectures](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

```sh
uv run --locked --group build python scripts/build-app.py \
  --arch arm64 --version 0.1.0 --build 1 --development \
  --output ".context/app-packaging/Switcher Probe.app"
uv run --locked python scripts/smoke-app.py \
  --app ".context/app-packaging/Switcher Probe.app" --arch arm64
```

For a certificate-signed test, use `--identity IDENTITY` in place of
`--development` and choose a new output path. The manifest in
`Contents/Resources/build.json` records the toolchain inputs and signing
mode. `--development` is ad-hoc. A certificate-signed probe still needs
release identity and notarization checks before distribution.

The smoke test verifies all Mach-O slices, minimum versions, library paths
and signatures, then runs the app with a synthetic home and system-only
PATH from a temporary directory. It checks CLI help, config initialization
/ validation, JSON status, the bundled backend, synthetic identity metadata,
packaged TLS roots and helper startup. The helper probe reports current TCC
trust without starting the socket server or prompting for permission.

Open the app with Finder or `open ".context/app-packaging/Switcher Probe.app"`.
Click the swap icon in the macOS menu bar to view configured accounts,
the last monitor status, and pending recovery counts. The menu refreshes on
open and has a manual refresh button. Pause and Resume update the existing
monitor’s pause preference. Quit closes the menu app. Any existing
monitor service continues running independently.

## Rebuild and relaunch

```sh
scripts/dev-app.sh
```

Builds an app signed with your Apple Development certificate (ad-hoc if none;
recovery cannot start from an ad-hoc build) into `~/Applications/AI Subscription Switcher Dev/`
(override with `AISUB_DEV_OUTPUT`), quits the running
SwitcherApp, opens the fresh build and keeps the two newest builds. Recovery starts automatically on launch when enabled in Settings.

## Working layout and open checks

- PyInstaller 6.22.3 uses a non-extracting bundle. Preserve the relative
  Frameworks/Resources symlinks when copying or archiving it. The spec
  packages the default config under its installed wheel resource name,
  includes claude-swap metadata and collects the certifi trust store.
  [PyInstaller macOS bundle notes](https://www.pyinstaller.org/en/stable/feature-notes.html)
- SwiftPM included an Xcode toolchain runtime search path in the helper on
  the tested machine. The build removes that path from the copied executable
  before signing. The smoke test checks that all local dependencies use
  bundle-relative locations or standard system directories.
- The arm64 smoke test passed with 11 Mach-O files and no extra entitlements
  specified. The certificate-signed helper reported Accessibility trusted on
  this machine, which already had a grant for the standalone helper. That
  result does not distinguish nested-helper attribution from an inherited
  grant. Confirm attribution, revoke/regrant and Keychain access with a
  fresh, quarantined Developer ID build on a test Mac.
- Both CI smoke jobs are configured. The Intel job has yet to run. The
  Developer ID notarization, downloaded-copy check and clean-machine TCC and
  Keychain checks remain open.


The app can start the embedded recovery monitor and Accessibility helper
from a certificate-signed build. In Settings, acknowledge the default
Claude profile. If the recognized legacy LaunchAgents are present, move
them first. Migration retains their definitions under
`~/Library/Application Support/ai-sub-switch/legacy-service-backup`.
Grant Accessibility and start recovery in the app. The app-owned monitor
uses the scoped queue and the native same-chat Conductor retry adapter.

The development build uses ad-hoc signing for its packaging smoke test.
Use an Apple Development certificate for local recovery testing. TCC
attribution can differ on a clean installation. Test it before relying on
app-owned native recovery.
