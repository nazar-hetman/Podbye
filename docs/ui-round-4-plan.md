# Round 4: plan

Written before any code changed and corrected where the work turned out
differently (marked *Changed*). Three inputs: the case matrix, the
separate read-only review of 22 December 2026, and the notes from using the
build. Every claim below was checked in the code or on the two saved scans of
drive C: and all drives (8,590 and 10,508 findings) and the live startup list.

## Part A: safety. All five claims hold

| # | What I found | What will change |
|---|---|---|
| 1 | Cleanup itself never deletes for good on its own. This flow *offered* it in two places: the panel's "Delete permanently…" and the cleanup dialog's "Review permanent deletion…". Worse, an unreadable Recycle Bin policy and an unsupported file system looked like a confirmed fit. | Both offers go. Too big, bin off, policy unknown and unsupported all say the same kind of thing: Podbye will not move this, nothing was moved, and what to try instead. Several items that are too big *together* are refused per drive, where a question used to let you lose the first ones. |
| 2 | `parts_to_remove` returned the Safe parts whenever no tick was left. | Three states: never chosen (Safe parts are the default), cleared (zero, button off), reset by Podbye (zero, and the panel says why). |
| 3 | 7 paths hold 17 findings in the latest scan, 18 hold 42 in the older one. The lookup kept one object per path, so an answer about logs could land on media. | One item key (path and type) for answers, selection, preview and confirmation. If two items still share a key, Podbye refuses to guess. |
| 4 | "Acme VPN Helper" with a publisher matched the word "helper" and came out Optional. | Remote-access evidence is read before the helper and update words, in the name, path, publisher, product and command. It can only make an entry stricter. |
| 5 | 1,104 of 8,590 saved paths no longer exist. They were still counted as recoverable. | A background check marks them. They say "No longer found at this path", count zero bytes and cannot be ticked. A drive that is not connected is called that, not missing. |

**Left alone:** Quick Cleanup has its own, separate permanent-deletion step with
its own dialog. It is a different flow, and three of the tests that cover it may
not be run here. The cleanup engine does not change either: it is the last guard,
and it already refuses.

## Part B: what was seen on real data

### gstreamer, and AI answers that disagree with the rule

**Cause.** The rule that counts source files saw a folder of headers and called
it a project. The rule that says "a folder directly in Program Files is an
installed program" ran later, but was not allowed to replace "project". Windows
lists GStreamer twice, as MSI packages that name no folder.

**Change.** In Program Files the place wins unless there is a real `.git`. Saved
scans are corrected as they are shown. The button is **Open Installed apps**.
The same mistake had made `WindowsPowerShell` a project; it becomes Protected.

**Disagreement in general.** The model ends its answer with one fixed word (keep,
uninstall, remove, parts or check), which Podbye reads and hides. Then:

- The rules always decide which buttons exist. An AI answer can never add one.
- If the AI is **more careful**, the removal button stops leading and the bottom
  line says the two disagree.
- If the AI is **less careful**, the buttons stay as they are, and a line says so.
- An answer without the word (every answer saved before today) claims nothing.

### Portable programs

The lead was not justified, and the two examples are two different things.

- **PyCharm:** Windows lists it at `D:\`, a drive letter that no longer exists.
  The folder on C: has its own `bin\Uninstall.exe`.
- **Discord:** has no entry in Windows' list on this PC, so "Installed apps"
  would be a dead end. It lives in AppData, which makes it an installed app, not
  a portable one.

A whole program is never led by the Recycle Bin any more. If the folder holds an
uninstaller, the button shows that file in Explorer. Podbye does not run it:
Windows does not vouch for it. Otherwise nothing leads, and recycling stays
available, outlined.

### Quick and Detailed

Agreed with the split. One correction: Quick is given up to eight *names* from
inside, so it can have seen "bin" and "lib". What it cannot know is what they
hold, and it wrote as if it did.

- **Quick:** what it is, and what happens if it goes. Labelled as based on the
  name, path and size. Told not to describe what subfolders hold.
- **Detailed:** only what was measured on disk: what fills it, and what can be
  made again. Told not to say what the folder is.
- The sample walks down through folders that hold a single folder, so gstreamer
  is measured at `1.0\msvc_x86_64`, where `bin` and `lib` are.

### Answer quality

- An answer in the wrong script is asked for once more. If the second one is
  wrong too, it is reported as failed and the saved answer stays.
- **"In use" from dates** came from my own prompt, which invited it. Now forbidden.
- **"Last active"** is not quite a modification date: it is Windows' last-access
  time, which antivirus and scans also touch. It proves as little, so the header
  shows only when the item last changed.

### Counters and Select all

One total per screen, at the top. The list says "first 250 shown — search or
filter for the rest". The hidden cap behind "5,000 of 5,651" goes from 5,000 to
10,000 items, and a line appears only when even that is not enough. Select all
takes only what Podbye calls Safe, and says so. Anything else is ticked by hand.

### Settings

With LM Studio connected, the Download field and button are replaced by one line
that says where LM Studio downloads models.

## Part C: a first-time user

**Agreed, a bottom line under the name is right.** It is the only sentence some
people will read, so:

- **It comes from the rules, never from the AI.** It has to be right before
  anyone asks a model, and it must match the button. The AI can change it in one
  way: a more careful answer turns it into "The AI says to keep this, Podbye's
  rules say it can go". *Changed:* "I cannot tell, check first" does not count as
  a disagreement.
- **Startups gets the same line**, from its own rules. *Changed:* it replaces the
  old "Recommendation:" sentence.
- **Low confidence** is said as such: "Podbye does not know what this is", with
  no hint that removing it is fine.
- **Old results:** it gives the verdict and adds that a new scan comes first.
- **A disabled button is never the brightest thing.** *Changed:* it also shrinks
  to its text. Without a fill it was still the widest thing on the panel.
- "File checks cleanup needs" becomes plain words. Review, Optional and the
  others are explained where the pointer rests on them.

**Not doing:** hiding Why, AI and What's inside behind a click. They are the
evidence for the line above, and hiding them would ask people to trust it blind.

## Banner spacing

The rescan notice touches whatever is under it because the page has no spacing
between its rows. The notice gets its own margin, so this holds on every view.

## The review's eight cases

They become tests, with pass or fail reported in
[the matrix](ui-case-matrix.md).
