# Releasing AI Subscription Switcher

The first release is 0.1.0 alpha. The source repository is currently private.
Review the branches, tags, issues, and pull requests you intend to expose before
changing its visibility, or use a dedicated public repository. Update the
package URLs if the public repository differs from the current origin.

1. Review the MIT license and the compatibility notes in the README.
2. Run the Package checks workflow on the release commit. Download the
   `python-distributions` artifact from that run.
3. Verify the artifacts locally with `uvx --from twine twine check --strict dist/*`.
   Install the wheel in a fresh environment and run `aisub init` and
   `aisub validate`.
4. Create a draft GitHub release for `v0.1.0` on the reviewed commit. Use the
   changelog as the release notes. Attach the wheel and source archive, review
   the draft and publish it as a prerelease.
5. For PyPI, configure a [pending Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
   once the public repository and publishing workflow are in place. Alternatively,
   upload the verified distributions with `uv publish` from an authorized
   environment. Package name availability is only established at publication.
6. Smoke test the published artifact with
   `uv tool install 'ai-sub-switch[macos]==0.1.0'`.

The CI workflow builds and uploads artifacts to its own run. It does not publish
to PyPI or GitHub Releases. Package checks use synthetic data and need no
Conductor, Claude, Codex or Accessibility permissions.


## macOS app release candidate

The `Prepare notarized macOS artifacts` workflow needs one macOS runner per
architecture bearing the `aisub-release` label in the protected
`macos-release` environment. Provision those runners with the authorized
Developer ID certificate, a `notarytool` Keychain profile and the Sparkle
EdDSA signing key. Keep release runners isolated from PR workflows and
back up the signing key offline. Configure the workflow variables for the
Team ID, signing identity, Keychain profile/account, public key, HTTPS
download prefix and the two feed URLs. Feed paths must end in
`appcast-arm64.xml` and `appcast-x86_64.xml`.

The builder pins the Sparkle 2.10.1 archive by checksum. An updater-enabled
build requires the archive path, destination architecture feed and public
key at build time. The update gate refuses an update check while recovery
owns the shared lock or has an unconfirmed submission. Stop recovery in
Settings before running an update rehearsal. The build verifies signed feeds
and update archives before extraction.
[Sparkle signing and key rotation](https://sparkle-project.org/documentation/)

Use `scripts/verify-app.py --production` for the Developer ID and runtime
checks. `scripts/build-release.py` then notarizes and staples the app and
DMG, generates a signed appcast, and emits checksums for review. The workflow
uploads candidate artifacts for review. Publish the immutable DMGs before
the corresponding feeds, after clean-machine acceptance. Mark Intel
**beta, live recovery not verified on Intel** until its live tests pass.
