# Podbye

Podbye is a Windows desktop utility for understanding storage use, reviewing
cleanup candidates, and reviewing startup items before making changes.

It is currently in beta. Review recommendations and selected targets before
removing anything.

## What to expect from the Beta

Podbye is designed to be cautious: when it cannot classify something with
enough confidence, it leaves it for review instead of treating it as safe to
clean.

Some applications, files, or components may still be classified incorrectly or
remain unrecognized, especially in unusual or unsupported layouts. Some workflows, interface details, or translations may still need refinement as Podbye is used on more real-world systems.

Please report anything incorrect, confusing, or unexpected through
[GitHub Issues](https://github.com/nazar-hetman/Podbye/issues). A screenshot
and a short description of what you expected are especially useful.

## Install

Use the Windows installer from [project releases](https://github.com/nazar-hetman/Podbye/releases)
for a standard installation, or download the portable ZIP and run `Podbye.exe`
from the extracted folder. Current Windows builds are unsigned, so SmartScreen
may warn on first run.

Windows 10 (1809 or later) or Windows 11, 64-bit, is required. Run as your ordinary user; inaccessible
paths are skipped. Keep the entire portable folder, including `_internal`.
To update, quit Podbye first and install the newer build, or extract its ZIP
into a new folder. Settings and scan history are shared between builds.
Uninstalling does not re-enable disabled startup items; re-enable them in
Podbye or Task Manager first if desired. The uninstaller offers to remove
settings/history; local AI explanation caches may remain in LocalAppData.

To run from source, see [DEVELOPMENT.md](DEVELOPMENT.md).

## Privacy and AI

Podbye has no cloud service or backend and sends no telemetry.

AI is optional; analysis, cleanup, and startup management work without it.

Analysis and cleanup run on your computer. AI features can run directly on your
computer, or you can configure an AI runtime on another computer you own on your
private local network, such as Ollama. Podbye does not use public AI endpoints.
When you choose a private-LAN AI server, the information needed for that AI
analysis is sent to the server you configured over your local network.
Use a server you trust: the runtime controls how it stores or forwards that
information. Podbye refuses redirects and bypasses system/environment proxies.

Downloading a model from Settings asks your Ollama runtime to fetch it; Ollama
downloads it from the internet. Podbye itself makes no internet request.

## Cleanup safety

Cleanup uses the Windows Recycle Bin by default. Emptying the Recycle Bin is an
optional, separately confirmed permanent action and cannot be undone.

Choosing the Recycle Bin is not consent to permanent deletion. Windows removes
an item outright when it exceeds the drive's Recycle Bin quota, or when the bin
is switched off for that drive, and reports it as a success either way. Before
moving an item, Podbye checks the Recycle Bin policy and skips targets known not
to fit, disabled bins, and unreadable or Windows-managed quotas. If policy
verification is unavailable, open the drive's Recycle Bin Properties, enable
recycling and set a custom size before retrying. Podbye uses Windows'
explicit recycle-on-delete API, refuses permanent-delete callbacks, and
requires a per-item Recycle Bin receipt before reporting success.

When the bin refuses otherwise eligible local items, the cleanup result may
offer **Review permanent deletion**. It lists the exact items left on disk.
You must confirm again, and deletion cannot be undone. Changed, protected,
kept, linked, or recognized cloud-synced targets are refused. Recoverable
space is an estimate based on file sizes, and actual disk space may differ.

Protected paths, and folders you mark Keep, are never cleaned. Podbye shows
the target and method before it acts.

Links and junctions are skipped during scans and refused as cleanup targets,
including paths accessed through a link or junction. Folders containing links
or junctions are also refused when selected as a whole. Cloud detection covers
standard provider folder names and OneDrive account/environment locations.
Other custom sync locations may not be detected: removing files there can also
remove their cloud copies. Review the selected paths before confirming cleanup.

Scans above 50,000 filesystem items save a compact snapshot. Completed Adaptive
scans retain their grouped results; All files snapshots may retain totals only.
Interrupted large scans restart from their selected roots when resumed, rather
than continuing with missing per-file data. Summary-only snapshots require a
rescan before individual files can be reviewed or cleaned.

Podbye calls something Safe only with evidence beyond its name: a known
application cache location, a folder that is part of a software project, or
what the folder actually contains. Anything less is left for you to review.
Results saved by an older version of Podbye must be scanned again before they
can be cleaned up.

## Startup items

Podbye explains each startup entry and can disable or re-enable user-level Run
entries and Startup-folder shortcuts through Windows StartupApproved state.
It preserves the command/shortcut and verifies each write. System-wide entries
and scheduled tasks remain read-only; manage those in Task Manager or Task
Scheduler. A change affects future logins and does not stop a running app.

## Languages

The interface is available in English, Ukrainian, Spanish, German, French, and
Polish. The operator feed and canonical storage categories intentionally remain
English where they represent technical or product identifiers.

## Support Podbye

If Podbye is useful to you and you'd like to support its continued development, you can do so on
[Ko-fi](https://ko-fi.com/nazarhetman). It is entirely optional.

## Documentation

- [Development guide](DEVELOPMENT.md)
- [Build and release guide](BUILD.md)
- [Contributing](CONTRIBUTING.md)
- [Semantic pipeline](SEMANTIC_PIPELINE.md)
- [UI design rules](DESIGN_RULES.md)

## License

Podbye is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE).
See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for bundled dependency
notices.
