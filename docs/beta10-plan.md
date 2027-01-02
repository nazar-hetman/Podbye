# Beta.10 plan

What beta.10 should fix, most important first. "Left over" marks what was noted
during beta.9 and not picked for beta.10 yet. Measurements come from one PC.

## The way to 1.0

Beta.10 was not published, and there was no release candidate: everything below went
into 1.0.0 directly (January 2027). The earlier plan is kept as it was.

Podbye stays in beta until it has proved itself on other people's PCs.

1. **Beta.10:** everything under "Planned" is built. Still open: a real all-drives
   scan and cleanup in the built app, which also covers the items marked "needs
   real-world check".
2. **Release candidate,** without new features. A cleaned folder shows its new size,
   the cause of the folders refused as "changed" is known, and either the Windows
   checks for NTFS, exFAT, FAT, FAT32 and ReFS are done or cleanup is limited to the
   file systems that were checked.
3. **1.0:** after a few weeks in which several other people used the candidate without
   a wrong deletion, a lost History or a crash.

Restoring from History can wait until after 1.0. Signing the app would help new users
trust it, but 1.0 doesn't depend on it.

## Planned

1. **Rating badge cut off in Findings. Done.** A list long enough to scroll
   squeezed its rows to 54 px while they need 55 to 57, so the badge lost its
   bottom edge: on the open row at 100% scaling, on every row at 150% and 200%.
   A row now keeps the height its contents need.
   Test: `tests/test_a_rating_has_its_own_column.py`.
2. **Order-dependent test. Done.**
   `test_restored_version_3_results_equal_a_current_scan` replaces the location
   rule to imitate version 3, but `finding.py` keeps the function it first looked
   up. Alone, the stand-in was kept for the rest of the process. After other
   tests it never reached single files, so the test passed without checking how
   their ratings are brought up to date. The app never replaces that rule and
   can't show the difference.
   Test: `tests/test_saved_scan_migration.py`.
3. **Memory on all-drives scans. First step done.**
   Texts that many files share are held once, and the second list of all paths
   is dropped when the walk ends. Measured with 1.3 million made-up files: 1,126
   bytes a file before and 810 now, and 1,473 before and 1,035 now at the peak,
   while the files are grouped. For 5.4 million files that means a peak of about
   5.2 GB instead of 7.4 GB (worked out, not measured). The results are
   identical.
   Measured in the built app on 1 January 2027: a peak of 4.49 GB for 5.1 million files
   and folders on all drives. The estimate for that many was 4.9 GB. Every scan
   writes its peak memory, in total and by stage, to the diagnostics log in
   `%LOCALAPPDATA%\Podbye\diagnostics`, under `=== SCAN`. The two newest logs with
   only that are kept. Test: `tests/test_a_scan_logs_its_peak_memory.py`.
   Test: `tests/test_memory_of_a_large_scan.py`.
   A second step would have to change how a file is stored: its name is held next
   to the path that ends in it, and six AI fields are kept for every file although
   few are ever filled in.
4. **First opening of a large category. Done, needs real-world check.** Beta.9
   took 3.0 s for 7,425 items. The rows a screen can show are now built at once
   and the others in steps, and an empty Keep list is answered without asking
   the disk. Measured from source with 7,333 made-up items: 2.2 s before; now
   0.9 s with an empty Keep list and 1.7 s with something in it.
   Still to do: time it in the built app after a real all-drives scan.
   Tests: `tests/test_a_long_list_is_built_in_steps.py` and
   `tests/test_large_scans_stay_quick.py`.
   The rest: with something in the Keep list, every path is still resolved on disk
   (about 0.7 s), because a link can lead into a kept folder. Sorting and counting
   the list takes about 0.5 s.
5. **GPL and Microsoft's runtime files. Done.** An additional permission (GPLv3,
   section 7) allows sharing Podbye together with `MSVCP140*.dll`,
   `VCRUNTIME140*.dll` and `mfc140u.dll`. The copyright holder approved the wording.
   It is in `THIRD-PARTY-NOTICES.md`, linked from `README.md`; `LICENSE` is
   unchanged.
6. **README pictures. Done.** Home, Findings, Analyze, History, Quick Cleanup and
   Startups are new, and so are the four Ukrainian ones. All of them show made-up
   data; the old Home, Analyze and History pictures showed a real session. Home was
   drawn again with the layout from item 12.
7. **Work from `wip/after-beta-9`. Done,** except what is listed at the end of
   "Later". Review it and bring it to `dev` as separate
   commits, each with its tests: a warning when a scan can't be saved, faster
   saving, reasons in the user's language, Podbye's rating in AI prompts, and
   dialogs that fit their text. The branch conflicts with `dev`, so take one topic
   at a time. It also puts handled problems in the diagnostics log and calls
   unreadable folders unreadable. Its guard against two copies of Podbye is already
   in beta.9.
   - **Save warning. Done.** A scan that can't be saved is said once, with the
     reason, and goes to the diagnostics log. AI answers and comparisons added
     later that can't be saved only go to the log.
     Tests: `tests/test_a_failed_scan_save_is_shown.py` and
     `tests/test_a_lost_scan_save_leaves_a_trace.py`.
   - **Faster saving. Done.** Saving a finished scan of 49,999 made-up files takes
     0.85 s instead of 3.0 s. Beta.9 opens what is saved now: checked with its own
     code on a History with scans of both versions.
     Test: `tests/test_saving_a_scan_is_fast_and_compatible.py`.
   - **Reasons in the user's language. Done** for Findings; Startups already had it.
     The age of old items is added when a reason is shown, so the reason keeps its
     translation. In scans saved by beta.9 or earlier, a reason that names a program
     or folder stays English until the next scan.
     Test: `tests/test_reasons_follow_the_language.py`.
   - **Handled problems in the diagnostics log. Done.** At most 50 warnings a run,
     the same one at most three times, and never at the cost of a crash log.
     Test: `tests/test_handled_warnings_reach_the_diagnostics_log.py`.
   - **Unreadable folders. Done.** They are still refused, now with the right reason.
     Test: `tests/test_an_unreadable_folder_is_not_called_a_link.py`.
   - **Dialogs that fit their text. Done.** Ask AI, the busy and the closing question
     grow with their text and scroll when the screen is full; message boxes and long
     tooltips wrap. Tests: `tests/test_text_fits_its_window.py` and
     `tests/test_ai_answer_box_fits_its_answer.py`.
   - **Podbye's rating in AI prompts. Done.** The rating and its reason are sent as
     context. No dates: models read them as proof of use. In a small trial with made-up
     items a rating that was too low did not make the model advise removal.
     Test: `tests/test_ai_prompts_carry_podbyes_own_verdict.py`.
8. **Qt tests in two parallel CI jobs. Done.** In the first run the two jobs took
   7 min 41 s and 9 min 25 s. Their tests add up to 15 min 12 s, which is what one
   job would have needed on those machines.
   The jobs share the test files by recorded time (`tools/qt_test_times.json`), not by
   number. `tools/check_test_split.py` fails when the jobs together do not run every
   test exactly once. Each job reports its own destructive tests and its time.
   Most times are now the ones GitHub measured, adjusted for how fast each machine was.
   In that run one machine took about 1.7 times as long as the other for the same work,
   so the jobs took 8 min 8 s and 5 min 26 s. No split can plan for that.
   GitHub cut the list of times off; later runs publish all of it.

### New features, after the fixes above

9. **Drive space on Home. Done, needs real-world check.** A card shows
   free and used space for each drive, and marks one with less than a tenth free. It
   is read when Home opens, when the user returns to Podbye and when the Recycle Bin
   was emptied. Each drive is asked on a thread of its own, so one that hangs delays
   neither the window nor the others. An empty card reader, a drive locked by
   BitLocker, a network drive out of reach and discs are left out.
   Still to do: try it in the built app. Network drives, card readers and BitLocker
   were only tested with imitated answers from Windows.
   Test: `tests/test_home_shows_drive_space.py`.
10. **What grew since the last scan. Done, needs real-world check.** A scan's details
    in History (on Home until item 12) name up to five folders that grew by 50 MB or more between the last scan and the
    one before of the same place, and open each in Findings. A folder counts with
    everything in it, and growth is named once, at the innermost folder that explains
    it. If "All drives" had other drives the time before, only the ones in both scans
    are compared. Reading two all-drives scans takes 0.5 s off the window's thread.
    Still to do: look at it in the built app after a real scan.
    Test: `tests/test_history_shows_what_grew.py`.
11. **Packaged apps in Startups. Done.** Apps from the Store and other MSIX packages
    declare their startup task in their manifest, not in the registry or the Startup
    folder, so Podbye missed all of them. They are now listed with the name, publisher
    and state Windows shows. Compared with Windows' own list on one PC: all 28 apps are
    there with the same state, 12 of them packaged. They can be switched off and on as in Windows Settings > Apps >
    Startup: Podbye writes the same values and reads them back. What a policy decides is
    left alone.
    Tests: `tests/test_packaged_startup_apps.py` and
    `tests/test_packaged_startup_switch.py`.
12. **Home in a new order. Done.** The all-time total and the scan's figures come first,
    then the drives, then the analysis with "Open Findings".
    Test: `tests/test_home_cards_align.py`.
13. **An action for what has no checkbox. Done, needs real-world check.** A program opens
    its uninstaller or its entry in Windows Settings. A folder of several projects has
    "Delete whole folder": the first question lists the projects with their sizes and says
    when the Recycle Bin can't hold them, the second is the usual one. Protected and kept
    items stay, and so do links, items named like a Windows folder, and paths too long to
    open: the cleanup engine refuses a folder that holds any of them, so they are left out
    and listed first. Version history (`.git`) goes with its project unless it changed
    after the scan. Checked without deleting on seven real folders of up to 419 GB.
    Recycling leaves the empty folders, as it does everywhere in Podbye.
    Test: `tests/test_delete_whole_folder.py`.
14. **VS Code's folder is one item. Done.** `.vscode` in the user's profile was read as a
    folder of projects, because every extension has a `package.json`. It is application
    data now, extensions included, without "Delete whole folder". The `node_modules` in
    the extensions are no longer rated Safe, and copies of extension files are only shown.
    Scans saved before are put right when they are opened.
    Test: `tests/test_vs_code_data_is_one_item.py`.
15. **One size for a folder of projects. Done.** The list and the panel gave only the files
    that belong to none of the projects (6.7 GB), while "Delete whole folder" gave all of
    it (33.2 GB). The row, the panel, the sorting and the AI question use the whole folder
    now, and the panel says how much of it is inside and how much is other files. Category
    and Home totals count each row's own bytes as before, so nothing is counted twice.
    Test: `tests/test_a_folder_of_projects_shows_its_full_size.py`.

16. **Uninstallers Windows does not list. Done, needs real-world check.** PyCharm has a
    working `bin/Uninstall.exe` and no entry in Windows' list, so Podbye only showed the
    file. It now runs one it recognises by what it is, after one question: Inno Setup with
    its log, an uninstaller made by NSIS, an MSI package that Windows has installed, or a
    file signed by the same publisher as the program. Anything else is still only shown.
    The question names folders and files that look like the user's own.
    Test: `tests/test_a_recognised_uninstaller_can_run.py`.

17. **After an uninstall. Done, needs real-world check.** When Podbye's window is activated,
    and for a while after it has opened an uninstaller, it compares Windows' list and the
    program's folder with the scan. A program that is gone leaves Findings, what it freed is
    in History and in the all-time total as "program removed", and what it left is a finding
    of its own. An update, a cancelled uninstaller, an unplugged drive or a list that cannot
    be read change nothing. Older scans show it too, and it is counted once.
    Test: `tests/test_a_program_that_was_uninstalled.py`.

18. **Duplicates. Done.** Every copy has its own "Show in Explorer" and "Copy path". The
    list shows and sorts by what would be freed, with the size of all copies named beside
    it. Copies that are only shown give the size of all copies.
    Test: `tests/test_copies_have_their_own_buttons.py`.

19. **"Actions ↓" only when needed. Done.** It is there while the action buttons are below
    the visible part of the panel.

20. **A Python environment is one item. Done.** Parts of conda environments and venvs were
    rows of their own: 2,283 `__pycache__` folders marked Safe and `site-packages` as
    Unknown. They belong to the environment now and have no checkbox or button, in scans
    saved earlier too. Test: `tests/test_a_python_environment_is_one_item.py`.

21. **A card for each drive. Done.** The cards on Home wrap, up to four in a row, and say
    when a drive is USB, a network drive or a memory card.
    Test: `tests/test_home_shows_drive_space.py`.

## Left over from beta.9

Not picked yet, in suggested order.

### Could lose or misreport something

- **Old sizes after a restart. Done.** A scan is saved once, when it completes, and
  a cleanup only corrected the rows in memory. Recycling takes the files and leaves
  the folder, so after a restart the folder was found and shown with its old size.
  The cleanup's record is now applied each time the scan is opened. A file restored
  from the Recycle Bin counts again. This also corrects earlier cleanups.
  Test: `tests/test_a_cleaned_folder_keeps_its_new_size.py`.
- **Left over:** an emptied folder stays in the list as "0 B".
- **Left over:** some files with extended attributes, such as drivers, count as "changed"
  right after a scan, so they can't be cleaned up. Windows gives their attributes
  differently in a folder listing (0x20) and for the file itself (0x40020).
- **Folders refused as "changed". Done.** One real cleanup left seven cache folders of
  Steam in place although nothing in them had changed. The check also compared the
  folder's own size and an internal NTFS bit (0x10000000, "has an index of names").
  Windows can report both differently while a program has the folder open, or just
  after. They are now left out for folders. Every entry inside is still compared.
  Reproduced on one of the seven; the other six fit the pattern. Which program had
  them open is unknown. Test: `tests/test_an_open_folder_is_not_a_changed_one.py`.
- **Windows qualification.** Done after beta.10 on test disks, see
  `docs/native-qualification.md`.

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
- **"Today" in History. Done.** It said "Today" for anything less than 24 hours old, so
  a scan from yesterday afternoon still read "Today 14:20" after midnight. It now goes
  by the calendar day. Test: `tests/test_history_says_today_by_the_calendar.py`.
- **Left over:** sidebar buttons and drop-downs have no name for screen readers.

### Work waiting on a local branch

- **Left over, `proto/beta9-restore`:** a prototype for restoring items from the
  Recycle Bin. See "Later": it is planned for 1.0.1.

### Build

- **Left over:** `actions/checkout@v4` and `actions/setup-python@v5` were built
  for Node.js 20, which GitHub is retiring. Update both.
- **Done:** the Qt job had grown from about 10 minutes to 16–19. Screens that tests
  forgot to close stayed for the rest of their batch and slowed every later style
  sheet; they are now removed after each test. GitHub's machines also differ: one
  commit took 10 minutes in one run and 16 in another.

## Later

Ideas from a review of the app's features, not planned for beta.10.

- **Restore from History: planned for 1.0.1.** Checked before 1.0.0 and found too
  large to add right before the release. Today items are
  restored by hand in the Recycle Bin. It moves real files, so it needs thorough
  testing on Windows. The prototype is in `proto/beta9-restore`.
- **Folders to leave out of a scan.** Keep prevents cleanup, but a kept folder is
  still scanned.
- **More in Quick Cleanup:** thumbnail caches, crash dumps and shader caches.
- **Export** of findings or a cleanup report as CSV.
- **Size map:** folders as blocks by size.
- **Filters** by minimum size, age and file type.
- **Windows' own large files:** a link to the Windows settings for the hibernation
  and paging files.
- **Keyboard shortcuts** for the whole app. Names for screen readers are listed
  above, under "Behaviour and accessibility".
- **Reminder to scan again,** off by default.
- **Update check,** only if the user turns it on, because it goes online.

Still in `wip/after-beta-9`, to be adapted by hand:

- **Stored AI answers:** open the saved answer again without asking the model.
- **Home:** no row of zeros before the first scan.
- **History:** lifetime totals behind a button, and both lists equally tall.
- **Startups:** filters share a row when they fit, and nothing is said twice.
- **Findings:** the total only inside the chart, which gets a name for screen readers.
- **Analyze and Settings:** without small captions such as "// stdout" and "strings".

Not wanted: registry cleaning, "PC boosters" and automatic deletion. They go
against asking before anything is removed.
