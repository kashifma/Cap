# Self-built Cap for Windows

This fork of [CapSoftware/Cap](https://github.com/CapSoftware/Cap) builds an unsigned Windows x64 installer from source. Cap's commercial licence applies only to the binaries Cap distributes. It does not apply to copies built from source, so this build is used under the repository's own licences: AGPLv3, and MIT for the `cap-camera*` and `scap-*` crates.

## Changes from upstream (1 December 2026)

| File | Change |
|---|---|
| `apps/desktop-gpui/src/store.rs` | `INITIAL_SERVER_URL` sets the default server at build time from `CAP_INITIAL_SERVER_URL`. Pro-gated client features are unlocked when the app points at a server other than Cap Cloud (`is_self_hosted`), and that server's own rules apply. |
| `apps/desktop-gpui/src/auth.rs` | An empty server URL falls back to `INITIAL_SERVER_URL`. |
| `apps/desktop-gpui/src/main_window.rs` | The plan badge shows "Pro" only for a paid Cap plan. |
| `apps/desktop-gpui/src/installer.rs` | Builds made with `CAP_SELF_BUILD` don't check Cap's update feed, which would replace this build with Cap's official binary. |
| `apps/desktop-gpui/tauri.selfbuild.conf.json` | Turns off updater artifacts, which need Cap's signing key. |
| `.github/workflows/windows-selfbuild.yml` | Builds the NSIS installer on a Windows runner and publishes it as a release in this repository. |

Pointed at Cap Cloud (`https://cap.so`), the app behaves exactly as upstream, and Cap's plans and limits still apply.

## Building

1. Put your Cap server URL, for example `https://cap.example.com`, in `selfbuild-server-url.txt` on the `selfbuild` branch. To override it, set the `CAP_SERVER_URL` repository variable (**Settings → Secrets and variables → Actions → Variables**).
2. Push to the `selfbuild` branch, or choose **Run workflow** under **Actions → Windows self-build**. The first build can take an hour or more. Later builds reuse the cache.
3. Download `Cap-selfbuild_<version>_x64-setup.exe` from the release or from the run's artifacts.

To update, sync `main` with upstream (**Sync fork**), rebase `selfbuild` onto it, check that these changes still apply, and push.

## Notes

- The installer is unsigned. Windows SmartScreen will warn on first run: choose **More info → Run anyway**.
- The app keeps Cap's name and app identifier, so it is likely to install over an official Cap install on the same PC rather than alongside it.
- If you give this build to anyone outside your organisation, AGPLv3 requires you to offer them the corresponding source, which is this repository at the release's commit.
