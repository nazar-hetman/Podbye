# Detail panels: case matrix from real results

What each kind of item shows in the Findings and Startups panels, which button
leads, and why. Collected at `469dea7` from the two saved scans on this PC
(8,590 and 10,508 findings) and the live startup list, read-only: 47 findings
and 10 startup entries. The matrix is implemented in
[finding_case.py](../app/models/finding_case.py) and
[detail_actions.py](../app/models/detail_actions.py).

## The short version

1. **Real cause of the mess: the panel had no notion of a case.** Text and
   buttons were picked in several places, by category, by type and by words found
   in a label. One item now has one case, and the case decides everything.
2. **"Run uninstaller" appears only where Windows lists an uninstaller that
   belongs to that folder.** Podbye used to miss most of them.
3. **A group explains and removes its own parts.** One total, one button.
4. **An unknown folder has no headline button**, because Podbye has nothing to
   recommend.
5. **Quick and Detailed are two saved answers.** Looking never runs anything;
   only "Ask again" replaces one.

## The matrix: Findings

Every panel has the same order: name, type, path, facts, verdict, Why, action,
then the small row (Open in Explorer, Copy path, Keep). Open in Explorer is
always in the small row and never anywhere else.

| Case | Real examples | Why says | Leading button | Also offered |
|---|---|---|---|---|
| Program with its own uninstaller | VLC, VS Code, Ollama, MEmu, Miniconda | Windows lists this as an installed program: *name* | **Run uninstaller** | – |
| Folder holding several programs | Steam, NVIDIA Corporation (4 each) | Windows lists 4 installed programs inside this folder | **Open Installed apps** | Recycle, outlined |
| Program without a findable uninstaller | Tailscale, FFmpeg, Microsoft SDKs | A program's folder, recognised by where it is | **Open Installed apps** | Recycle, outlined |
| Portable program | PyCharm, Discord | A program kept in its own folder. No uninstaller found | **Move to Recycle Bin** when Safe or Optional | – |
| Store app's data | Teams, Clipchamp | Data of an app installed through the Microsoft Store or Windows | **Open Installed apps** | Recycle, outlined (it only resets the app) |
| Windows component | Windows Defender, Common Files, Edge and Copilot | Podbye will not remove this | none | – |
| Cache group, some parts Safe | Google, Forge, Microsoft | What its parts have in common, plus the largest part's own reason | **Move N safe parts to Recycle Bin** | Tick parts to choose others |
| Group with nothing Safe | NVIDIA update cache, Code, Temp | Same | Move parts, **disabled until you tick one** | – |
| Plain cache, temp or log folder | .cache, Crash Dumps, a Chrome cache part | The detector's reason, or what the type is | **Move to Recycle Bin** | – |
| Unknown folder | Cache – Plugins, symbols, Packages | Podbye could not tell what this is for | none | Recycle, outlined |
| App data, browser profile, personal files | lmstudio, Chrome Data, an .mp4 | What is lost if you remove it | none | Recycle, outlined |
| Dev project | A large app project, LLaMA-Factory | Keep the source. Only generated parts are worth clearing | **Review N generated parts**, when they are listed | Recycle, outlined |
| Dev workspace | A folder of several projects | A folder that holds several separate projects | none | Open a project inside |
| Protected | C:/Windows, pagefile.sys, Installer cache | Podbye will not remove this, and the rule | none | – |
| Kept | Crash Dumps, marked Keep | You are keeping this | none | Remove from Keep |

None of the projects rendered here has generated parts listed, so *Review N
generated parts* is covered by tests and earlier sample renders only.

### When a button is disabled

The reason is always the one line directly above the button.

| Reason | Applies to |
|---|---|
| Rescan required | Everything that removes. Opening Installed apps and reviewing parts still work. |
| Folder is larger than the Recycle Bin | Whole-folder recycling (a dev project, 62.3 GB against 49.7 GB) |
| Nothing ticked | Groups with no Safe part; file lists |

A *file* too big for the bin is not blocked: it says it will be deleted
permanently and asks. Group parts that fit one by one but not together also ask,
because Windows would push out the first ones.

### Where the text comes from

1. The detector's stored reason, when it says something about the item ("Chrome
   rebuilds it as you browse; your passwords … are untouched").
2. Otherwise a sentence about the type. Stored reasons that only name a rule are
   dropped: "entity type: mixed_folder", "Known monolith distribution: ffmpeg",
   "Content analysis".
3. The second line says what removing it means, always from the type.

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
| Remote access or VPN | Tailscale, OpenVPN | Review: disable only if you never connect to this PC remotely | Switch under Why, or Task Manager when shared |
| Hardware or Windows component | ASUS, SecurityHealth | Review | Change in Task Manager; no Ask AI |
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
- **No box means it cannot be removed here:** protected, kept, workspaces, and
  programs with their own uninstaller.
- Clicking the rest of the row still only opens the item. "Selected" now means
  ticked, nothing else, and the top button says *Move selected to Recycle Bin*.

## AI analysis: quick and detailed

| | Quick | Detailed |
|---|---|---|
| Reads | Name, path, type, size, counts, Podbye's verdict | The same, plus the folder: largest subfolders, file types by size, newest change, share untouched for a year |
| Answers | What is this, do I need it? | What fills the space, which parts can be downloaded or made again, which cannot, what to remove |
| Reading the disk | none | 0.04–4 s here |
| Answer from your local model | 20–26 s | 62–86 s |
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

## Left as it is

- **Whole-app classification.** Windows components are corrected when the
  Findings list is shown. The overview cards still count them by the stored
  verdict. The proper fix is a detector rule, which needs a new results version.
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
