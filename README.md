<p align="center">
  <img src="branding/cycle/png/podbye-cycle-256.png" width="96" alt="Podbye Cycle logo">
</p>
<h1 align="center">Podbye</h1>
<p align="center"><em>Take care of your system.</em></p>
<p align="center">Understand what takes up your disk space before deciding what to remove.</p>
<p align="center">
  <a href="https://github.com/nazar-hetman/Podbye/releases/tag/v1.0.0-beta.7"><strong>Download beta.7</strong></a> ·
  <a href="https://github.com/nazar-hetman/Podbye/issues">Report an issue</a> ·
  <a href="https://github.com/nazar-hetman/Podbye/discussions">Discussions</a>
</p>

Podbye is a Windows desktop utility for exploring storage, reviewing cleanup candidates and managing startup items. It helps you decide what to keep and what to remove, rather than treating every unfamiliar file or large folder as unnecessary.

It runs locally, sends no telemetry and does not require an account or an AI model. Optional AI explanations use a runtime on your computer or a private local network.

## Download

**Public download · 1.0.0-beta.7 · Windows 10 (1809+) / Windows 11 · x64**

The source tree targets **1.0.0-beta.8**. The cleanup safeguards described below apply to this development version. The downloads and screenshots on this page are from beta.7.

| Download | Description |
| --- | --- |
| [Windows installer](https://github.com/nazar-hetman/Podbye/releases/download/v1.0.0-beta.7/PodbyeSetup-1.0.0-beta.7.exe) | Standard installation with Start Menu shortcuts and an uninstaller. |
| [Portable ZIP](https://github.com/nazar-hetman/Podbye/releases/download/v1.0.0-beta.7/Podbye-1.0.0-beta.7-windows-x64.zip) | Extract the entire folder and run `Podbye.exe`. |
| [Release notes and checksums](https://github.com/nazar-hetman/Podbye/releases/tag/v1.0.0-beta.7) | Release details, SHA-256 checksums and dependency source archives. |

Podbye is free to use for noncommercial purposes under the [PolyForm Noncommercial License 1.0.0](LICENSE).

The Windows builds are unsigned, so SmartScreen may show a warning. Download only from the project's official release page and verify the SHA-256 checksum if you are unsure. The Qt and PySide source archives attached to the release are provided for dependency licensing; they are not needed to run Podbye.

## What you can do

| Feature | What it helps you do |
| --- | --- |
| Storage analysis | Explore disk usage and understand which files and folders take up space. |
| Cleanup findings | Review classified candidates, their sizes and the reasons behind their classifications. |
| Quick Cleanup | Review common cleanup targets without starting a full storage analysis. |
| Duplicate detection | Find duplicate files and review which copies Podbye proposes to keep or remove. |
| Keep and protection | Mark important paths to keep and review protected or uncertain items. |
| [Project caches](#project-cache-inspection) (development build) | Inspect protected projects and choose verified Python bytecode or Flutter test files for recycling. |
| Cleanup history | See previous operations and distinguish recycled bytes from permanently deleted bytes. |
| Startup management | Understand startup entries and disable or re-enable supported user-level entries. |
| Optional local AI | Ask for explanations using a local or private-LAN AI runtime. |

Podbye includes four visual themes (Forest, Amber, Black and Paper) and six interface languages: English, Ukrainian, German, Spanish, French and Polish. Some technical identifiers intentionally remain in English.

## Screenshots

Home, Analyze and History show a real beta.7 session. Quick Cleanup and Startups use sample data. See the [Findings screenshot](docs/screenshots/uk/findings.png) and [other Ukrainian screenshots](docs/screenshots/uk).

![Home dashboard with storage totals, a risk breakdown and a completed Adaptive scan](docs/screenshots/en/home.png)

| Analyze · Forest | History · Forest |
| --- | --- |
| ![Analyze showing a completed Adaptive scan and storage grouped by category](docs/screenshots/en/analyze.png) | ![History showing cleanup receipts and previous analyses side by side](docs/screenshots/en/history.png) |

| Quick Cleanup · Amber | Startups · Paper |
| --- | --- |
| ![Quick Cleanup with temporary files and browser cache candidates before confirmation](docs/screenshots/en/quick-cleanup.png) | ![Startups showing sample Windows startup entries, risk indicators and an entry inspector](docs/screenshots/en/startups.png) |


## What to expect from the beta

Podbye is under active development. Classification is a recommendation, not a guarantee that a file is unnecessary. Review selected paths and the proposed cleanup method before confirming any removal.

If something cannot be classified with enough confidence, Podbye leaves it for review. Unusual application layouts, custom sync locations and other unfamiliar data may still be classified incorrectly or remain unrecognized.

Feedback on incorrect classifications, confusing workflows and unexpected behavior is particularly useful. Please use [GitHub Issues](https://github.com/nazar-hetman/Podbye/issues/new/choose) for bug reports and feature requests. Include your Podbye version, steps to reproduce and a screenshot if helpful. Remove personal paths and sensitive information before posting. For general discussion, use [GitHub Discussions](https://github.com/nazar-hetman/Podbye/discussions).

## Installation and updates

Run Podbye as your ordinary Windows user; inaccessible paths are skipped. For the portable edition, keep the entire extracted folder, including `_internal`.

To update, close Podbye and install the newer build, or extract its portable ZIP into a new folder. Settings and scan history are shared between builds. Upgrading from beta.5 to beta.7 has been tested with user data preserved. Direct upgrades from beta.3 have not been verified.

Uninstalling does not re-enable disabled startup items. Re-enable them in Podbye or Task Manager first if desired. The uninstaller offers to remove settings and history; local AI explanation caches may remain in LocalAppData.

To run from source, see [DEVELOPMENT.md](DEVELOPMENT.md).

## Privacy and AI

Podbye has no cloud service or backend and sends no telemetry. Storage analysis, cleanup and startup management work without AI.

Optional AI features use a supported local runtime, such as Ollama or an OpenAI-compatible local server (including LM Studio). You can also configure a runtime on another computer on your private local network. Podbye does not use public AI endpoints.

If you choose a private-LAN server, the information needed for the AI analysis is sent to that server. Use a runtime you trust: its own settings determine how it handles or forwards that information. Podbye refuses redirects and bypasses system/environment proxies.

Downloading an AI model from Settings asks your Ollama runtime to fetch it from the internet. Podbye itself does not make that internet request.

## Cleanup safety

Cleanup uses the Windows Recycle Bin by default. Selecting the Recycle Bin is not consent to permanent deletion.

Windows can permanently delete items that exceed its Recycle Bin quota or reside on a drive where recycling is disabled. Podbye checks the drive's policy, skips targets known not to fit and refuses recycling when the policy is disabled or cannot be verified. It uses Windows' explicit recycle-on-delete API, refuses permanent-delete callbacks and requires a per-item Recycle Bin receipt before reporting success.

If policy verification is unavailable, open the drive's Recycle Bin Properties, enable recycling and set a custom size before retrying.

Automatic selection is limited to verified `.tmp` files in the local Windows Temp directory. Both creation and last modification must be at least seven days old. Quick Cleanup shows individual files and leaves browser caches for inspection. Review dependencies, project files and other findings before selecting them. Keep marks and protected paths still take precedence.

If a temporary file is busy, has changed or has disappeared, Podbye can show a shorter list of independently verified temporary files. Check the exclusions and the new total. Continuing requires your confirmation even if you normally skip the prompt. A changed folder cannot be approved this way.

Podbye checks the selected files against the scan before confirmation and again before processing each file. It leaves folders in place. A change to an ancestor, a link or a missing identity can block cleanup. Use a standard, non-elevated Windows session and a local NTFS drive. Close applications that might change the selected files while cleanup runs. Windows can still change a path between the last check and the Shell operation.

If the Recycle Bin is disabled or the selection exceeds its quota, **Review permanent deletion** may be offered for eligible local temporary files only. The separate confirmation lists the exact files. Podbye verifies and removes each one through the same open file handle. Permanent deletion cannot be undone. Cancelling stops further work. Emptying the Recycle Bin is a separate, confirmed, irreversible action.

Podbye requires explicit acknowledgment before recycling recognized cloud-synced files. Removing a synced file can also remove its cloud copy. Add custom sync locations in Settings. If Windows cannot report sync roots reliably, cleanup is blocked. Providers that do not register their locations can still go undetected.

History distinguishes successful recycling from permanent deletion. Recycled files can still occupy disk space. Podbye reports the sizes of processed items, not a measurement of actual free space gained.

### Project cache inspection

After a fresh scan, open a supported **Development Project** and choose **Inspect project cache**.
The project stays protected. Expand a category to see the individual directories and files.
Nothing is selected by default. **Check again** replaces the last inspection. Review the exact list
before sending files to the Recycle Bin. Confirmation is always required. The next test run or
import may take longer. Each action covers one project. The available size counts only the
files you can select, and excludes diagnostic folders and preserved files.

* The initial profiles cover timestamp-based CPython 3.12 bytecode with a matching source and
  Flutter 3.50.0 / Dart 3.14.0 test kernels. Flutter build data and merged Android libraries are
  shown for inspection only. Installed environments, dependencies and release outputs stay out.
* This action needs an ordinary local Git checkout on NTFS and a machine installation of Git for
  Windows. A project `.gitignore` must cover the file, which must also be absent from the index
  and HEAD. If a check fails, review the reason shown next to the folder. After a build or test
  finishes, choose **Check again**.
  Linked worktrees, incomplete Git evidence, sync locations, busy or unverified build environments
  (including running WSL) can prevent selection. Podbye never runs the project's build commands.
* A changed group or a failed move stops the project plan. Previously moved files stay in the
  Recycle Bin. There is no permanent retry for project caches. Reinspect before continuing.

### Large and interrupted scans

On Windows, large scans can use up to four local helper processes to verify regular files. These processes exit when the scan finishes or stops. Verification takes extra time and memory compared with beta.7. A scan resumed from a partial file list is available for inspection. Start a fresh scan before cleanup if Podbye cannot verify the complete selection.

### Saved scans

Scans above 50,000 filesystem items save a compact snapshot. Completed Adaptive scans retain their grouped results; All files snapshots may retain totals only. Interrupted large scans restart from their selected roots when resumed, rather than continuing with missing per-file data. Summary-only snapshots require a rescan before individual files can be reviewed or cleaned.

Cleanup requires a complete scan with current classification and file identities. Older scans, incomplete results and compact summaries without identities require a rescan. Complete current results older than 24 hours require another confirmation. Saved results never restore permission to delete files.

## Startup items

Podbye explains startup entries and can disable or re-enable user-level Run entries and Startup-folder shortcuts through Windows StartupApproved state. It preserves the command or shortcut and verifies each write.

System-wide entries and scheduled tasks remain read-only; manage those in Task Manager or Task Scheduler. Changes affect future logins and do not stop a running application.

## Documentation

- [Development guide](DEVELOPMENT.md)
- [Build and release guide](BUILD.md)
- [Contributing](CONTRIBUTING.md)
- [Semantic pipeline](SEMANTIC_PIPELINE.md)
- [UI design rules](DESIGN_RULES.md)
- [Security policy](SECURITY.md)

## Support Podbye

If Podbye is useful to you, you can optionally support its continued development on [Ko-fi](https://ko-fi.com/nazarhetman). Testing, feedback and issue reports are also welcome.

## License

Podbye is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). Commercial use is not granted under this license; see the full terms for details.

Bundled dependencies have their own licenses. See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) and [DEPENDENCY-SOURCES.md](DEPENDENCY-SOURCES.md).

Copyright (c) 2026 Nazar Hetman.
