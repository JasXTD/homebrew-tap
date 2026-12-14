# Download Engine for Homebrew

Install [Download Engine](https://jasxtd.github.io/Download-Engine/) on an Apple Silicon or Intel Mac from this project-maintained tap.

```sh
brew install --cask jasxtd/tap/download-engine
```

**Mac previews are ad-hoc signed and lack Apple notarization.** macOS may block the first launch. Homebrew checks the ZIP against the pinned SHA-256 digest. This does not certify the app or change Gatekeeper settings. See the [Mac release notes](https://github.com/JasXTD/Download-Engine/releases/latest) before installing.

## Update or remove

```sh
brew update
brew upgrade --cask jasxtd/tap/download-engine
```

To remove the app, run `brew uninstall --cask jasxtd/tap/download-engine`. This cask has no cleanup script that removes your queue or downloads.

## How updates work

[Update Download Engine](https://github.com/JasXTD/homebrew-tap/actions/workflows/update.yml) checks the latest published release twice an hour at minutes 13 and 43 UTC. Publishing a release updates the tap on the next successful check. Users choose when to upgrade. GitHub may delay scheduled jobs or [disable them after 60 days of repository inactivity](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule). The owner can re-enable the workflow and select **Run workflow** on `main` to check immediately.

The read-only job accepts an owner-published `vX.Y.Z` release from Download Engine’s main history. Each Mac ZIP and the checksum file must be uploaded by the owner. Both CPU builds must use the same channel. The job checks the actual ZIPs against GitHub’s asset digests and the release checksum file, then verifies the app’s identity, version, paths and executable architectures without running downloaded code. These checks share GitHub as their source of trust.

A separate job uses the tap’s temporary GitHub token to update only `Casks/download-engine.rb` after reproducing the verified cask hash. It rejects downgrades, same-version replacements, changed candidates and stale tap revisions. It uses no personal token or deploy key. Manual checks and successful publications run Homebrew install and uninstall checks on both Mac architectures without launching the app.

Report problems in [Download Engine issues](https://github.com/JasXTD/Download-Engine/issues). Include the macOS version, Mac architecture and Homebrew error. Leave out private links, cookies and credentials.
