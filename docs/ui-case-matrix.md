# Detail panels: case matrix from real results

What each kind of item shows in the Findings and Startups panels, which button
leads, and why. Collected at `469dea7` from the two saved scans on this PC
(8,590 and 10,508 findings) and the live startup list, read-only: 47 findings
and 10 startup entries. The matrix is implemented in
[finding_case.py](../app/models/finding_case.py) and
[detail_actions.py](../app/models/detail_actions.py).

Updated on 22 December 2026 for [round 4](ui-round-4-plan.md): the plain line
under the name, no permanent deletion, items that are gone, and programs that no
longer lead with the Recycle Bin.

Updated again the same day for [round 5](#round-5-installed-software), from a
fresh scan of C: (9,648 findings): installed software cannot be ticked or
recycled, and every button has its own line.

Updated in [round 7](#round-7-saying-things-once) from the scan of C: of 22
December, 20:08: each fact is said once, the grade is named as identification,
and both panels stop growing at 680 px.

## The short version

1. **Real cause of the mess: the panel had no notion of a case.** Text and
   buttons were picked in several places, by category, by type and by words found
   in a label. One item now has one case, and the case decides everything.
2. **"Uninstall…" appears only where Windows lists an uninstaller that
   belongs to that folder.** Podbye used to miss most of them.
3. **A group explains and removes its own parts.** One total, one button.
4. **An unknown folder has no headline button**, because Podbye has nothing to
   recommend.
5. **Quick and Detailed are two saved answers.** Looking never runs anything;
   only "Ask again" replaces one.
6. **One plain line under the name says what this is to you and what to do
   next.** It comes from Podbye's rules and always agrees with the button.

## The matrix: Findings

Every panel has the same order: name, the plain line, type and figures on one
line, path, verdict, Why, action, then the small row (Open in Explorer, Copy path, Keep). Open in Explorer is
always in the small row and never anywhere else, except for duplicates: there each copy has its own
"Show in Explorer" and "Copy path" beside its path.

| Case | Real examples | The line under the name | Leading button | Also offered |
|---|---|---|---|---|
| Program with its own uninstaller | VLC, VS Code, Ollama, MEmu, Miniconda | Installed software. If you don't need it, run its uninstaller. | **Uninstall…** | – |
| Folder holding several programs | Steam, NVIDIA Corporation (4 each) | Looks like installed software. If you don't need it, remove it through Installed apps. | **Uninstall in Settings…** | – |
| Program without a findable uninstaller | gstreamer, Fortinet, Tailscale, Microsoft SDKs | Same | **Uninstall in Settings…** | – |
| Program outside the install folders that Windows lists only by name | FFmpeg in C:/ffmpeg | Same | **Uninstall in Settings…** | Remove program folder…, asks first |
| Program with a recognised uninstaller Windows does not list | PyCharm | Installed software. If you don't need it, run its uninstaller. | **Uninstall…**, asks once | – |
| The same, but the uninstaller is not recognised | tests only | …run the uninstaller in its folder. | **Show its uninstaller** (opens the folder, runs nothing) | – |
| What a program left after it was uninstalled | tests only | Left behind by a program you uninstalled. Look inside, then remove it if you don't need what is there. | none | Recycle, outlined; has a checkbox |
| Part of a Python environment, in an older scan | site-packages, its `__pycache__` folders | Part of a Python environment. Leave it: the environment does not work without it. | none | – |
| Program Windows does not list, no uninstaller | Discord | …but no registered uninstaller was found. Look in Windows Settings > Apps, then in its folder. | none | Remove program folder…, asks first |
| Portable program | C:/AMD | No registered uninstaller found. … look in Windows Settings > Apps, then in its folder. | none | Remove program folder…, asks first |
| Game Windows does not list | tests only | An installed game. … uninstall it in its launcher. | **Uninstall in Settings…** | – |
| Leftovers of a removed program | MiniTool Partition Wizard 12, a small client program | No program is left in this folder. Look inside, then remove it if you don't need what is there. | none | Recycle, outlined; has a checkbox |
| Store app's data | Teams, Clipchamp | Belongs to an installed app. … uninstall it through Installed apps. | **Uninstall in Settings…** | Recycle, outlined (it only resets the app) |
| Windows component | Windows Defender, WindowsPowerShell, Edge and Copilot | Leave this alone. Windows or other programs may need it. | none | – |
| Cache group, some parts Safe | Google, Forge, Microsoft | Several things from one place. The parts marked Safe can go. | **Move N safe parts to Recycle Bin** | Tick parts to choose others |
| Group with nothing Safe | NVIDIA update cache, Code, Temp | …None is marked Safe, so look at each one first. | Move parts, **disabled until you tick one** | – |
| Plain cache, temp or log folder | .cache, Crash Dumps, a Chrome cache part | Safe to remove if you want the space back. | **Move to Recycle Bin** | – |
| Unknown folder | Cache – Plugins, symbols, Packages | Podbye does not know what this is. Look inside before you remove anything. | none | Recycle, outlined |
| App data, browser profile | lmstudio, Chrome Data | A program keeps your settings or data here. Keep it while you use that program. | none | Recycle, outlined |
| Personal files | an .mp4 | These look like your own files. Keep them unless you have another copy. | none | Recycle, outlined |
| Dev project | A large app project, LLaMA-Factory | Your project. Keep it, and clear only the parts tools made. | **Review N generated parts**, when they are listed | Recycle, outlined |
| Dev workspace | A folder of several projects | Several projects in one folder. Open one under “What's inside” to decide about it, or delete the whole folder. | none | **Delete whole folder…**, asks twice. Every finding inside opens |
| Protected | C:/Windows, pagefile.sys, Installer cache | Leave this alone. … | none | – |
| Kept | Crash Dumps, marked Keep | You chose to keep this, so Podbye leaves it alone. | none | Remove from Keep |
| No longer on disk | 1,104 saved items | This is already gone. Nothing to do. | none | Copy path |

### When the AI answer and the rules disagree

| The AI is | What changes | Real or tested |
|---|---|---|
| More careful than the rules | Removal stops leading but stays available. The line says the two disagree. | Tests |
| Less careful | Nothing. A note in the AI card says Podbye goes by its rules. | Tests |
| Unsure, or an answer saved before round 4 | Nothing is claimed | Tests |

What counts as "keep" had to be strict. Asked about five real caches, the local
model first said "keep" of three because they save time. It now means "something
would be lost for good or a program would break". The same five came back as
"remove", and LM Studio's folder, the Chrome profile and LLaMA-Factory as "keep".
One run each.

None of the projects rendered here has generated parts listed, so *Review N
generated parts* is covered by tests and earlier sample renders only.

### When a button is disabled

The reason is the line directly under that button.

| Reason | Applies to |
|---|---|
| Saved results, not checked again | Everything that removes. Opening Installed apps and reviewing parts still work. |
| Bin settings unreadable, or a program folder larger than the bin | Whatever it applies to |
| Nothing ticked | Groups with no Safe part; file lists |

When no Recycle Bin can ever take an item (the drive has none, its bin is off, or
one file or folder is larger than the bin holds), the button reads "Delete permanently…"
and opens a question of its own: how many, how much, why, "This can't be undone",
with Cancel as the default. For what Podbye advises keeping (rated Review, your
own files, databases) it says so with the reason, and the button works only after
"I understand this can't be recovered" is ticked. That is never offered for protected or kept items,
programs, duplicates shown for inspection only, or when the bin's
settings cannot be read. Several items that are too large only together are never
deleted for good: Podbye moves them one by one and leaves on disk what would push
the first ones out of the bin, and says so before and after. Quick Cleanup does
the same and names each item that stayed. A
button that is off for one of these reasons shrinks to its text, so it is not the
widest thing on the panel.

### Where the text comes from

1. The detector's stored reason, when it says something about the item ("Chrome
   rebuilds it as you browse; your passwords … are untouched").
2. Otherwise a sentence about the type. Stored reasons that only name a rule are
   dropped: "entity type: mixed_folder", "Known monolith distribution: ffmpeg",
   "Content analysis".
3. The second line says what removing it means, always from the type.

The first line never repeats the type or the plain line. It adds what Podbye
found: "In Windows' app list with its uninstaller, as “MEmu”."

### Which totals

| Number | Meaning |
|---|---|
| Under the name | What the item owns at scan time. For a group, the sum of its parts. |
| On the button | Exactly what the button removes. If the folder has clearly shrunk since the scan, the size on disk now. |
| "N items · size" over findings inside | All findings inside, including those too deep to have a row |

## The matrix: Startups

| Case | Real examples | Verdict | On/off control |
|---|---|---|---|
| Known app, yours to change | Teams, Grammarly | Optional | Switch at the top |
| Unclear, or no publisher | Flameshot, Ollama | Review | Switch under Why |
| Remote access or VPN | Tailscale, OpenVPN | Review: turn this off only if you never connect to this PC remotely | Switch under Why, or Task Manager when shared |
| Hardware or Windows component | ASUS, SecurityHealth | Review | Change in Task Manager; no Ask AI |
| Its program is gone | A vendor's helper (task), a game service (off) | Unchanged | As for its source. The line says the entry does nothing; for a task that is on, to look at it in Task Scheduler first |
| Scheduled task | Office Automatic Updates | By program | Change in Task Scheduler |

## What was wrong on real data

### The things you noticed

| You saw | Real cause | Now |
|---|---|---|
| Google explained as an installed app | Groups fell back to the type "application". All 36 groups in Cache & Temp did this, not just Google. | The text comes from the parts |
| Google 4.5 GB against Chrome 6.7 GB | The group also measured the folder its parts share. The extra was mostly the browser profile, which is a separate finding. | A group shows only its parts |
| Google had no removal button | Groups had none at all, and Ask AI on them did nothing | "Move 31 safe parts to Recycle Bin · 4.5 GB" |
| Plugins: huge Open in Explorer, gone from the small row | A deliberate rule from the last round ("unknown folders lead with Open"). It was wrong. | Rule removed |
| Plugins: Review with "Confidence: strong" | The score belonged to a rule that a later check had rejected | "Podbye could not identify this" |
| Selection in the left list feels clumsy | The list had **no** checkbox. The only one sat beside the title in the panel, and "selected" meant both "open" and "ticked". | See below |

### Also found

- **Most uninstallers were missed.** Detection kept only registry entries that
  state an install folder: 130 of 548 here. Of 129 programs on C:, 33 had a
  working uninstaller; now 52 do, 44 lead to Installed apps, 25 are protected and
  8 have only their folder to remove.
- **Windows' own folders could be recycled.** Windows Defender, Common Files,
  Internet Explorer and others, 21 folders in all, were "Installed application,
  Review". They are now Protected. The already protected Edge folder offered *Run uninstaller*; it
  no longer does.
- **Portable apps were told to use an uninstaller** they do not have.
- **Wrong totals elsewhere.** vcpkg build trees promised 15.5 GB when 133 MB is
  left. A project listed "1 items · 202 MB" over one row of 94 KB, because
  findings deeper inside were counted but not shown.
- **Protected items said "Confidence: uncertain"**, as if the protection were in
  doubt.
- **Startups:** OpenVPN was a "Security component". Four scheduled tasks had the
  program path cut to `C:\Program`, so they showed "No publisher" by mistake.

## Selecting in the left list

- **A real checkbox on every row that can be removed**, an outline when off and
  filled when on. The old empty box was a dark block that looked switched on.
- **A group's box has three states:** none, some (a dash) and all. "2 of 31
  selected" stands beside it. An older version was dropped because a closed
  group could not show this.
- **Ticking a group opens it**, so you always see what you selected.
- **No box means it cannot be selected:** protected, kept, workspaces, and
  every program. A workspace has its own button for all of it. A line above the list says so.
- Clicking the rest of the row still only opens the item. "Selected" now means
  ticked, nothing else, and the top button says *Move selected to Recycle Bin*.

## Round 5: installed software

**The old rule for the checkbox.** `can_tick()` refused a box only where a
runnable uninstaller was found. In the fresh scan 52 programs with an uninstaller
had none, and all 53 without one had a box. It was backwards.

**"No uninstaller found" says little.** Of the 53, 22 are in Windows' list anyway.
Fortinet runs two Windows services and is listed as "FortiClient"; .NET,
PowerShell and Razer are listed under names their folders do not carry.

### Who can be ticked or recycled

| Program | In C: | Checkbox | On the panel |
|---|---|---|---|
| Has an uninstaller | 52 | no | Uninstall… |
| In Program Files, or Windows lists it where installers put things | 37 | no | Uninstall in Settings… |
| Uninstaller only in its own folder (PyCharm, Webots) | 2 | no | Uninstall… if it is recognised, else Show its uninstaller |
| No other way out (Discord, C:/ffmpeg, C:/AMD) | 9 | no | Remove program folder…, asks first |
| Confirmed leftover | 5 | yes | Move to Recycle Bin, never pre-selected |

The same rules cover applications, portable programs, games and development
environments. Games are covered by tests only: the 84 "games" in this scan, not
counted above, are folders left by Podbye's own test runs.

- **Why the button is gone, not just demoted.** Where there is another way out,
  recycling is always the worse one: services keep files locked, so it can stop
  half way, and the Windows entry stays. *Open in Explorer* is still there.
- **Why it stays in one case.** A portable program has no uninstaller, so its
  folder is the only way to remove it. The question names the folder and its size,
  and No is the default. The panel first points to Windows Settings > Apps, because
  the program may be listed there under another name.
- **What counts as a leftover.** All three: it lies directly in Program Files or
  the user's Programs folder; every file was read and none can run; and neither
  Windows' list nor the Start Menu has the name. Anything unreadable, linked or
  over 2,000 entries does not count. NuGet's folder fails on the name: it holds
  settings Visual Studio reads.
- **Why a leftover stays Review.** MiniTool ShadowMaker's holds a small database.
- **Store app data keeps both buttons.** It is data, not the program. The line
  under Recycle says it only resets the app.

### What's inside

A folder that holds one folder is passed through until there is more than one
thing, and the panel names the place: "in 1.0\msvc_x86_64". Findings with a row
of their own do not count as a second thing.

A folder that holds 90% of the whole is opened as well, and what lies beside it
becomes the last row. MEmu now lists "MemuHyperv VMs 36.2 GB, image 3.7 GB,
Other, Outside MEmu 78 MB". Measured on 313 folders of the all-drives scan:

| Opened from | Folders opened | Still one row with 90% or more | Most in the "Outside" row |
|---|---|---|---|
| never (before) | 0 | 100 | none |
| 95% | 41 | 69 | 5% |
| **90%** | 54 | 55 | 9% |
| 80% | 73 | 55 | 19% |

Below 90% more folders open but no more of the one-row lists go away. The share
is of the whole folder at every level, not of the level above.

It stops where the next level says less:

- A folder of many small files is not opened. "photos 16.5 GB" would have become
  "Other 15.5 GB".
- A part with a name of its own, such as Steam's "Installed games", stays closed.
- A walk that ran out of time opens nothing, because the biggest folder so far
  may be nothing special.

### One line per button

Each consequence is under its own button and nearer to it than to the next one.
The same goes for the reason a button is off.

## Round 7: saying things once

| Fact | Where it is said, once |
|---|---|
| What to do | The plain line under the name |
| Type | A small label at the start of the figures |
| How sure Podbye is of the type, and from what | Beside the badge: "Identified: verified · Windows app list" |
| What Podbye found | First line of Why |
| What a button does | Under that button |

- **The grade.** "Confidence: verified" beside REVIEW read as being sure of the
  verdict. It names its evidence now: Windows app list, .git folder, the marker
  file, folder name, files inside, its location. Where the scan recorded none,
  only the grade is shown.
- **A matching folder name is "likely", not "verified".** `LLaMA-Factory/docker`
  was verified as Docker because of its name.
- **Heading of the list.** "What's inside", unless removal leads and something
  in the folder stays behind. Then the two lists are the result, and the heading
  is "What will happen". A card with only a button keeps "What will happen" too.
- **Unfinished measurements show again.** The old heading hid that Miniconda's
  list covered 10.2 of 25.4 GB.
- **Startups list.** A filled or hollow dot before the name says whether the
  entry starts with Windows. The badge is only the recommendation. A disabled
  row is dimmed as a whole, badge included. The filter chips carry the same dots
  and serve as the legend.
- **Startups panel.** No grade, because nothing measures one: "Identified by
  name, path or publisher" or "Not identified". Turning an entry back on is not
  called an exact restore; Podbye only changes the flag Windows reads.
- **Width.** Both panels stop at 680 px, about 95 characters a line. The list
  gets the rest.

| Panel width | 1080p before | 1080p now | 1440p before | 1440p now |
|---|---|---|---|---|
| Findings | 1,063 px | 680 px | 1,470 px | 680 px |
| Startups | 500 px | 667 px | 692 px | 680 px |

The price is a wide list at 1440p: name and badge are far apart, joined by the
row highlight.

## Round 8: fixes before the merge

| Case | What the panel does now |
|---|---|
| Identical files on different drives | Shows each copy with its drive, whole path and role. Offers none, counts nothing as reclaimable, also for saved results |
| Saved group that does not list the copy to keep, lists fewer copies than it counted, or has a drive Windows cannot confirm | The same: shown, nothing offered, nothing counted. Says that not every copy's place is recorded |
| One copy left | Real size of that copy, nothing offered |
| The copy to keep is gone, others remain | Says so, nothing offered until another scan |
| A copy on an unplugged drive | Stays in the list, marked as not connected |
| Protected item with files | Files listed without checkboxes; the toolbar button follows the same rule as the panel |
| Uninstaller | "Verified" and Uninstall… only while Windows lists it for this very folder. The list is read again at the click |
| Publisher left as "TODO: …" | Unknown publisher |
| Startup shortcut with arguments | The arguments count in the verdict, and a changed one is a new entry: old answers are dropped and the switch checks again |

## AI analysis: quick and detailed

| | Quick | Detailed |
|---|---|---|
| Reads | Name, path, type, size, up to 8 names from inside, Podbye's verdict | What was measured on disk: largest subfolders and file types, walking down through folders that hold a single folder |
| Answers | What is this, and what happens if it goes? | What fills the space, and what can be downloaded or made again |
| May not | Describe what subfolders hold; judge use from dates | Say again what the folder is; judge use from dates |
| Reading the disk | none | 0.04–4 s here |
| Answer from your local model | 12–41 s, one took 59 s with a second try | 28–97 s |
| Offered for | Every item except groups with no finding of their own | Folders only; a single file has nothing more to read |

The old detailed prompt gave the model the folder contents but asked the quick
question, so it took 24–45 s and mostly repeated the quick answer. The new one
asks its own question. On Miniconda it now separates `pkgs` (9.2 GB, can be
downloaded again) from `envs` (14.6 GB, may hold your own code), which the quick
answer cannot do. That costs time: about three times a quick answer. The time
limit for a detailed answer is therefore twice the one in Settings.

Times are single runs on an idle PC with qwen4-35b, so treat them as a guide.

**How it works now**

- Quick and Detailed are two views of saved answers. Switching runs nothing.
- An empty view says what that analysis would read. Its button runs it: *Ask AI*
  or *Run detailed analysis*.
- *Ask again* appears only on a view that has an answer and replaces only that
  one, once the new answer has arrived. If it fails or is stopped, the saved
  answer stays and one line says why.
- Findings keep both answers with the saved scan. Startups keep them until the
  app closes; the startup list is not saved anywhere.

## Beta.9: what no Recycle Bin can take

Round 4 removed permanent deletion from Findings altogether. That left files on
drives without a Recycle Bin, and files larger than the bin, with no way out.
"Delete permanently…" is back for exactly those, behind its own question (see
"When a button is off"). Case 4 below still holds for settings Podbye cannot read
and for protected items; an oversized single file and a bin that is off now lead to
that question instead of a refusal. exFAT, FAT32 and ReFS drives are no longer
refused: Windows keeps a Recycle Bin on every fixed drive.

## Beta.9: rows without a checkbox

- **Programs.** Where no uninstaller is registered, the Why block says so first. A
  portable program's folder can go to the Recycle Bin, by itself and after a
  question. A game's cannot: its launcher would still show it as installed. No
  program is ever deleted permanently.
- **Folders of several projects.** "What's inside" lists every finding inside, from
  every category and at any depth, 50 more per click, and each one opens. Before,
  only the open category counted and the rest was one line, "2646 more, deeper
  inside, 37.2 GB", that opened nothing. A line under the list says how much of the
  folder belongs to none of them.
- **An item opened this way** may have no row in the open list. Its panel then has
  no checkbox, but the same buttons as anywhere else.
- **The hint above the list** names what is in the list: programs, folders of
  projects, or both.

## The review's eight cases

Asked for in the separate review. "Pass" means an automated test with made-up
files and recorded buttons, unless it says otherwise.

| # | Case | Before round 4 | Now | Checked by |
|---|---|---|---|---|
| 1 | Saved Safe cache, no file checks, owns nothing itself | Not tested | Pass | `test_the_eight_cases_worth_checking.py` |
| 2 | Four findings at one path | **Fail:** an answer about logs could land on media | Pass | `test_items_that_share_a_path.py` |
| 3 | Keep the chosen part, or clear the last tick | **Fail:** went back to every Safe part | Pass | `test_finding_cases.py`, `test_the_eight_cases_worth_checking.py` |
| 4 | Too big and Protected; too big database; bin off; settings unknown | **Fail:** offered permanent deletion; unknown counted as a fit | Pass; since beta.9 a too big database can be deleted for good, after its own question | `test_detail_panel.py`, `test_the_eight_cases_worth_checking.py` |
| 5 | Disabled system entry and enabled task, program gone | **Fail:** did not say the program is gone | Pass | `test_the_eight_cases_worth_checking.py` |
| 6 | Unrecognised VPN helper; program changed under the old name; answer in another language | **Fail:** the helper came out Optional, and the old answer moved to the new program | Pass, with one difference | `test_detail_actions.py`, `test_two_ai_answers.py` |
| 7 | Both answers saved; refresh stopped or failed; restart | Pass | Pass for Findings | `test_two_ai_answers.py`, `test_the_eight_cases_worth_checking.py` |
| 8 | One file moved, one locked, one not confirmed | Not tested | Pass | `test_the_eight_cases_worth_checking.py` |

- **Case 6:** the review wanted the old answer kept and labelled when the program
  behind an entry changes. Podbye drops it instead: an answer about another
  program is worse than none, and asking again takes seconds.
- **Case 7:** Startups answers last until the app closes, so a restart loses them.
- **Case 8:** the file nobody could confirm stays in the list, is not counted and
  is never tried again by itself.

## Left as it is

- **Whole-app classification.** Windows components are corrected when the
  Findings list is shown. The overview cards still count them by the stored
  verdict. The same goes for gstreamer in scans saved before round 4: it shows as
  an installed program but stays listed under Dev Artifacts. A new scan files it
  under Applications.
- **"Look in Installed apps" can point at another copy.** When only the name
  matches (FFmpeg), Podbye cannot know it is the same one, so it opens the list
  and runs nothing.
- **Ask AI on groups** without a folder finding of their own is hidden: there is
  no item to save the answer with. Open a part to ask.
- **Generated parts not listed as findings** get no button. LLaMA-Factory's
  5.2 GB `venv` is one; parts filed under Cache & Temp are not offered from Dev
  Artifacts either.
- **Large scans reopen as "Rescan required"**, so removal is off after a restart.
  That is the cleanup safety rule, not the panel.
- **Quick Cleanup** still says items "can be restored from there".
- **Some scanner reasons are English in every language**, about 27 on this scan:
  "codex appears to be installed (found in PATH) — keep this data", "Shared
  support folder — not tied to a single application". They never had
  translations.
