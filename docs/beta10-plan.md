# Beta.10 plan

What beta.10 should fix, most important first. "Left over" marks what was noted
during beta.9 and not picked for beta.10 yet. Measurements come from one PC.

## Planned

1. **Rating badge cut off in Findings. Done.** A list long enough to scroll
   squeezed its rows to 54 px while they need 55 to 57, so the badge lost its
   bottom edge: on the open row at 100% scaling, on every row at 150% and 200%.
   A row now keeps the height its contents need.
   Test: `tests/test_a_rating_has_its_own_column.py`.
2. **Order-dependent test.**
   `test_restored_version_3_results_equal_a_current_scan` in
   `tests/test_saved_scan_migration.py` passes in the full suite and fails when
   it, or its file, runs alone. The reason text for `C:/Program Files` differs
   between the migrated and the current result; the rating is the same. Find out
   what an earlier test leaves behind, and whether the app can show the
   difference too.
3. **Memory on all-drives scans.** About 1.2 KB is held for every file: 2.1 GB
   was measured after 1.64 million files, and 6-7 GB is the estimate for 5.4
   million. The files need a leaner form in memory.
4. **First opening of a large category.** 3.0 s for 7,425 items and 1.7 s for
   2,716. 250 rows are built at once, and every path is checked against the Keep
   list. Build the rows in steps.
5. **GPL and Microsoft's runtime files.** `MSVCP140*.dll`, `VCRUNTIME140*.dll`
   and `mfc140u.dll` are not under a GPL-compatible license. Write a short
   additional permission (GPLv3, section 7) that allows shipping them with
   Podbye, and mention it in `README.md` and `THIRD-PARTY-NOTICES.md`. The
   wording is for the copyright holder to approve.
6. **README pictures.** They are still from beta.7. New pictures with made-up
   data exist for Findings and Startups. Home, Analyze, History and Quick Cleanup
   still need new ones, and so do the Ukrainian versions.

## Left over from beta.9

Not picked yet, in suggested order.

### Could lose or misreport something

- **Left over: a scan that can't be saved fails silently.** A warning exists on
  the local branch `wip/after-beta-9`.
- **Left over: old sizes after a restart.** A cleaned folder shows its old size
  again after Podbye restarts, and stays in the list as "0 B" before that.
  Acting on it is safe, because the disk is checked again.
- **Left over: folders refused as "changed".** One real cleanup left seven cache
  folders of Steam in place. Their dates were older than the
  scan and the same check passes now. The reason is unknown.
- **Left over: Windows qualification.** NTFS, exFAT, FAT, FAT32 and ReFS are
  still "Pending" in `docs/native-qualification.md`. Recycling and restoring were
  tried by hand on NTFS and exFAT only.

### Speed

- **Left over:** opening a saved scan (1.6 s) and starting the app (1.4 s) hold
  the window up.
- **Left over:** stalls of up to 0.65 s while a finished scan is grouped.
- **Left over:** Startups stalls for 0.5 s, because the scheduled tasks are read
  on the window's thread.
- **Left over:** "Stop & Quit" takes about 10 s in the first seconds of a large
  scan.

### Behaviour and accessibility

- **Left over:** after a restart, Findings doesn't open the last scan by itself.
- **Left over:** Quick Cleanup counts folders in its summary and files in its
  rows, so the two numbers differ.
- **Left over:** sidebar buttons and drop-downs have no name for screen readers.

### Work waiting on local branches

- **Left over, `wip/after-beta-9`:** handled problems in the diagnostics log,
  faster saving of scans, dialogs that grow with their text, unreadable folders
  called unreadable, reasons for old items in the user's language, and Podbye's
  own rating in AI prompts. It conflicts with `dev`, so bring it over topic by
  topic. Its guard against two copies of Podbye is already in beta.9.
- **Left over, `proto/beta9-restore`:** a prototype for restoring items from the
  Recycle Bin. Decide whether to continue it.

### Build

- **Left over:** `actions/checkout@v4` and `actions/setup-python@v5` were built
  for Node.js 20, which GitHub is retiring. Update both.
- **Done:** the Qt job had grown from about 10 minutes to 16–19. Screens that tests
  forgot to close stayed for the rest of their batch and slowed every later style
  sheet; they are now removed after each test. GitHub's machines also differ: one
  commit took 10 minutes in one run and 16 in another.
