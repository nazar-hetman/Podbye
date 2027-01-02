<p align="center">
  <img src="branding/cycle/png/podbye-cycle-256.png" width="96" alt="Podbye Cycle logo">
</p>
<h1 align="center">Podbye</h1>
<p align="center"><em>Take care of your system.</em></p>
<p align="center">Understand what takes up your disk space before deciding what to remove.</p>
<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue" alt="License: GPL-3.0-or-later"></a>
</p>
<p align="center">
  <a href="https://github.com/nazar-hetman/Podbye/releases/tag/v1.0.0-beta.10"><strong>Download beta.10</strong></a> ·
  <a href="https://github.com/nazar-hetman/Podbye/issues">Report an issue</a> ·
  <a href="https://github.com/nazar-hetman/Podbye/discussions">Discussions</a>
</p>

<p align="center">
  <img src="docs/media/podbye-beta9-hook.gif" width="960" alt="Podbye beta.9: storage overview, one scan with its duplicate and AI stages, ratings, an AI answer, selecting duplicate copies, the Recycle Bin confirmation and History">
</p>

Podbye is a Windows desktop utility for exploring storage, reviewing cleanup candidates and managing startup items. It helps you decide what to keep and what to remove, rather than treating every unfamiliar file or large folder as unnecessary.

It runs locally, sends no telemetry and does not require an account or an AI model. Optional AI explanations use a runtime on your computer or a private local network.

## Download

**Current public beta: 1.0.0-beta.10 · Windows 10 (1809+) / Windows 11 · x64**

| Download | Description |
| --- | --- |
| [Windows installer](https://github.com/nazar-hetman/Podbye/releases/download/v1.0.0-beta.10/PodbyeSetup-1.0.0-beta.10.exe) | Standard installation with Start Menu shortcuts and an uninstaller. |
| [Portable ZIP](https://github.com/nazar-hetman/Podbye/releases/download/v1.0.0-beta.10/Podbye-1.0.0-beta.10-windows-x64.zip) | Extract the entire folder and run `Podbye.exe`. |
| [SHA256SUMS.txt](https://github.com/nazar-hetman/Podbye/releases/download/v1.0.0-beta.10/SHA256SUMS.txt) | Checksums of every file in the release. |
| [Release notes](https://github.com/nazar-hetman/Podbye/releases/tag/v1.0.0-beta.10) | What changed, known issues and dependency source archives. |

Podbye is free software under the [GNU GPL, version 3 or later](LICENSE).

### Check the download

The Windows builds are unsigned, so SmartScreen may show a warning. Download only from the project's official release page. To check the installer, run this in PowerShell in the folder you downloaded it to:

```powershell
(Get-FileHash .\PodbyeSetup-1.0.0-beta.10.exe -Algorithm SHA256).Hash.ToLower()
```

The result must be the same as the line for that file in `SHA256SUMS.txt`. If it is not, do not run the file. If it is, choose **More info → Run anyway** in the SmartScreen window.

The Qt and PySide source archives attached to the release are provided for dependency licensing; they are not needed to run Podbye.

## What you can do

| Feature | What it helps you do |
| --- | --- |
| One scan | Scan folders or whole drives. Duplicate comparison and optional AI explanations are stages of the same run, each with its own progress bar. |
| Home | See what you have cleaned up so far, the result of the last scan and the free space of each drive. |
| Findings with ratings | See what takes up space, by category and size. Each item is rated Safe, Optional, Review or Protected, with the reason. What has no checkbox still has an action: a program opens its uninstaller or Windows Settings, and once it is gone Podbye records what that freed; a folder of several projects can be deleted as a whole after two questions. |
| Ask AI | Ask what one item is and what happens if you remove it, using an AI runtime you run yourself. Nothing is asked automatically unless you turn that on. |
| Duplicates | **Your files** can be cleaned up: **Keep one copy, select the rest** keeps the newest copy of each. **Copies inside apps and builds** are listed read-only, because programs need them. |
| Selecting | **Choose files…** picks individual files in a folder, **Select what fits** stays within the Recycle Bin's limit, and **Select by risk…** works in disposable categories such as caches, logs and archives. |
| Quick Cleanup | Review common cleanup targets without starting a full storage analysis. |
| Recycle Bin by default | Nothing moves until you confirm. Permanent deletion always has its own confirmation. |
| Keep and protection | Mark important paths to keep. Kept and protected items are never cleaned up. |
| History | See each cleanup, with recycled sizes, permanently deleted sizes and removed programs kept apart, and which folders grew between two scans of the same place. |
| Startups | Understand startup entries, including apps installed as packages (Microsoft Store or MSIX), and turn packaged apps and supported user-level entries off or on again. |

Podbye includes four visual themes (Forest, Amber, Black and Paper) and six interface languages: English, Ukrainian, German, Spanish, French and Polish. Paths, model names and a few diagnostic lines stay as they are.

## Screenshots

The animation at the top shows beta.9. The pictures below show beta.10 with sample data only: the programs, files and sizes are made up. There are also [Ukrainian screenshots](docs/screenshots/uk).

![Home dashboard with the all-time cleanup total, storage totals, the free space of each drive and a completed Adaptive scan](docs/screenshots/en/home.png)

![Findings with a rating for every item and the parts of the selected one](docs/screenshots/en/findings.png)

| Analyze · Forest | History · Forest |
| --- | --- |
| ![Analyze showing a completed Adaptive scan and storage grouped by category](docs/screenshots/en/analyze.png) | ![History showing cleanup receipts and previous analyses side by side](docs/screenshots/en/history.png) |

| Quick Cleanup · Amber | Startups · Paper |
| --- | --- |
| ![Quick Cleanup with temporary files and browser cache candidates before confirmation](docs/screenshots/en/quick-cleanup.png) | ![Startups with a rating for every entry and an AI explanation of the selected one](docs/screenshots/en/startups.png) |


## What to expect from the beta

- **Memory:** scanning several large drives at once can use about 4.5 GB of RAM (measured with 5.1 million files and folders). On a PC with 8–16 GB, scan one drive at a time.
- **Large categories:** a category with thousands of items can take a few seconds to open the first time.

Podbye is under active development. Classification is a recommendation, not a guarantee that a file is unnecessary. Review selected paths and the proposed cleanup method before confirming any removal.

If something cannot be classified with enough confidence, Podbye leaves it for review. Unusual application layouts, custom sync locations and other unfamiliar data may still be classified incorrectly or remain unrecognized.

Feedback on incorrect classifications, confusing workflows and unexpected behavior is particularly useful. Please use [GitHub Issues](https://github.com/nazar-hetman/Podbye/issues/new/choose) for bug reports and feature requests. Include your Podbye version, steps to reproduce and a screenshot if helpful. Remove personal paths and sensitive information before posting.

If Podbye crashed, add its log: **Settings → About → Open diagnostics folder**, or `%LOCALAPPDATA%\Podbye\diagnostics` if Podbye no longer opens. The newest file that is not empty says where it stopped. Logs stay on your computer and hold no scan results, but an error can name the file it was about, so read the log before you post it.

For general discussion, use [GitHub Discussions](https://github.com/nazar-hetman/Podbye/discussions).

## Installation and updates

Run Podbye as your ordinary Windows user; inaccessible paths are skipped. For the portable edition, keep the entire extracted folder, including `_internal`.

To update, close Podbye and install the newer build, or extract its portable ZIP into a new folder. Settings and scan history are shared between builds. Only one copy of Podbye runs at a time; starting it again brings the open window forward.

Uninstalling does not re-enable disabled startup items. Re-enable them in Podbye or Task Manager first if desired. The uninstaller offers to remove settings and history; local AI explanation caches may remain in LocalAppData.

To run from source, see [DEVELOPMENT.md](DEVELOPMENT.md).

## Privacy and AI

Podbye has no cloud service or backend and sends no telemetry. Storage analysis, cleanup and startup management work without AI.

Optional AI features use a supported local runtime, such as Ollama or an OpenAI-compatible local server (including LM Studio). You can also configure a runtime on another computer on your private local network. Podbye does not use public AI endpoints.

If you choose a private-LAN server, the information needed for the AI analysis is sent to that server. Use a runtime you trust: its own settings determine how it handles or forwards that information. Podbye refuses redirects and bypasses system/environment proxies.

Downloading an AI model from Settings asks your Ollama runtime to fetch it from the internet. Podbye itself does not make that internet request.

## Cleanup safety

Cleanup uses the Windows Recycle Bin by default. Selecting the Recycle Bin is not consent to permanent deletion.

Windows can permanently delete items that exceed its Recycle Bin quota or reside on a drive where recycling is disabled. Podbye checks the Recycle Bin on fixed NTFS, ReFS, exFAT, FAT and FAT32 drives. It treats removable and network drives as having no bin. It checks the drive's policy, skips targets known not to fit and refuses recycling when the policy is disabled or cannot be verified. It uses Windows' explicit recycle-on-delete API, refuses permanent-delete callbacks and requires a per-item Recycle Bin receipt before reporting success. On exFAT, FAT, FAT32 and ReFS that receipt is Windows' record of the path and size, which cannot tell apart a file replaced by another of the same size at the last moment.

Real cleanups on small test disks, through Podbye's own code ([how, and what is not covered](docs/native-qualification.md)):

| | NTFS | exFAT, FAT32, FAT | ReFS |
| --- | --- | --- | --- |
| Files and folders reach the Recycle Bin, unchanged and counted correctly | Yes | Yes | Yes |
| Bin off or item too large: nothing goes, permanent deletion is asked separately | Yes | Yes | Yes |
| The space gained is the space promised | Yes | Yes | Yes, after up to half a minute |
| A replaced file, or an edited one, is left alone | Yes | Yes, except the case below | Yes |
| Duplicates: one copy always stays | Yes | Yes | Yes |

exFAT, FAT32 and FAT do not record when a file was last changed. If a program edits a file there after the scan and keeps both its size and its date, as some encrypted containers do, Podbye cannot notice. The confirmation says so when a selection is on such a drive. Deleting one of a file's two names (a hard link) frees nothing, and Podbye counts it as zero.

When recycling a folder selection, Podbye recycles each scanned file individually after checking it against the scan, and leaves the folders on disk — even after they become empty. (This applies to recycling; permanent deletion still removes emptied folders.) Windows moves whatever file is at a path when it acts: if another program replaces a file at that moment, a different file can reach the Recycle Bin. Podbye checks the outcome Windows reports for each file: if it detects that Windows moved a different file than the one checked, cleanup stops, the result says so, and that file is not counted as freed space. This check has been tested only with simulated Windows responses. Avoid cleaning folders other programs are writing to, and check the Recycle Bin before emptying it. If Windows cannot confirm an outcome, cleanup stops — check both the original location and the Recycle Bin, then scan again. File-level cleanup also leaves in place any file that lacks matching scan identity evidence, including all results saved by beta.7 or earlier; those need a new scan before they can be cleaned file-by-file.

If policy verification is unavailable, open the drive's Recycle Bin Properties, enable recycling and set a custom size before retrying.

When the Recycle Bin can never take an otherwise eligible local target (the drive has none, its bin is turned off, or the file or folder is larger than the bin), Podbye may offer **Delete permanently…**. It lists the exact items with their number, size and the reason, and requires a separate, explicit confirmation with Cancel as the default. For anything Podbye advises keeping (rated Review, your own files, databases) it says so, gives the reason, and deletes only after you tick "I understand this can't be recovered". It is not offered for protected or kept items, installed programs, duplicates shown for inspection only, or when the bin's settings cannot be read. Permanent deletion cannot be undone, and History records it as permanent. Cancelling a deletion in progress stops further work; items already permanently deleted cannot be restored. Emptying the Recycle Bin is also a separate, confirmed, irreversible action.

Cleanup checks protected paths, Keep decisions, the confirmed selection and changes to the targets. Links and junctions are skipped during scans and refused as cleanup targets, including paths accessed through them. Folders containing links or junctions are refused when selected as a whole.

Podbye requires explicit acknowledgment before recycling items it recognizes as cloud-synced, and refuses their permanent deletion. Cloud detection covers standard provider folder names and OneDrive account/environment locations. Other custom sync locations may go undetected. Removing a synced file can also remove its cloud copy.

History distinguishes successful recycling from permanent deletion. Recycled files can still occupy disk space. Podbye reports the sizes of processed items, not a measurement of actual free space gained. Recycled files are restored from the Windows Recycle Bin; Podbye does not provide its own restore action. File-level recycling turns one folder into many separate Recycle Bin entries: in Explorer, sort the Recycle Bin by Original Location and use multi-select to restore the items you need.

### Saved scans

Scans above 50,000 filesystem items save a compact snapshot. Completed Adaptive scans retain their grouped results; All files snapshots may retain totals only. Interrupted large scans restart from their selected roots when resumed, rather than continuing with missing per-file data. Summary-only snapshots require a rescan before individual files can be reviewed or cleaned.

Podbye reclassifies supported saved results from classifier versions 3 and 4 with the current rules when they are opened, without a full filesystem rescan. Classifier versions 1 and 2 require a new scan. Other cleanup checks, including checks for changed targets, still apply to restored results.

Before cleanup, results more than a day old trigger a confirmation that recommends scanning again, because files and folders may have changed since the scan. This applies to all results, not only restored ones. File-level cleanup additionally checks every file against its scan identity; files without that evidence are left in place and need a new scan.

## Startup items

Podbye explains startup entries and can disable or re-enable user-level Run entries and Startup-folder shortcuts through Windows StartupApproved state. Apps installed as packages (Microsoft Store or MSIX) are switched the way Windows Settings > Apps > Startup does it, unless a policy decides. Podbye preserves the command or shortcut and verifies each write.

System-wide entries and scheduled tasks remain read-only; manage those in Task Manager or Task Scheduler. Changes affect future logins and do not stop a running application.

## Documentation

- [Development guide](DEVELOPMENT.md)
- [Build and release guide](BUILD.md)
- [Contributing](CONTRIBUTING.md)
- [Semantic pipeline](SEMANTIC_PIPELINE.md)
- [UI design rules](DESIGN_RULES.md)
- [Security policy](SECURITY.md)

## Acknowledgments

Thanks to [@slawa19](https://github.com/slawa19) for [PR #8](https://github.com/nazar-hetman/Podbye/pull/8) and [PR #9](https://github.com/nazar-hetman/Podbye/pull/9). PR #8 proposed checking each cleanup target's Windows file identity from scan to execution, protecting Keep decisions from stale or damaged settings, tying permanent deletion to verified file handles, and leaving folders in place. PR #9 suggested recording Windows error codes for cleanup outcomes and a smoke check of the packaged app. Podbye has implemented these ideas independently since beta.8; neither pull request was merged as code.

## License

Podbye is free software: you can redistribute it and/or modify it under the terms of the [GNU General Public License](LICENSE) as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version (`GPL-3.0-or-later`). It is distributed in the hope that it will be useful, but without any warranty.

This applies from 1.0.0-beta.9 on. Earlier releases were published under the PolyForm Noncommercial License 1.0.0.

An [additional permission](THIRD-PARTY-NOTICES.md#additional-permission-for-microsofts-runtime-libraries) under section 7 of the GPL allows sharing Podbye together with Microsoft's Visual C++ runtime and MFC libraries, which come with it.

Bundled dependencies have their own licenses. See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) and [DEPENDENCY-SOURCES.md](DEPENDENCY-SOURCES.md).

Copyright (c) 2026 Nazar Hetman.
