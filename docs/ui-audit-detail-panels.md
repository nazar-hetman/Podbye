# Detail panels: component audit

Findings and Startups detail panels, compared with each other, with the lists
beside them and with Quick Cleanup.

Audited at `041ab8a`. Amber theme, English, 1180 × 880 window. The screens are
the real widgets drawn offscreen with sample data; sizes, fonts and colours are
read from the widgets after layout, not from the stylesheets. Images:
[before](ui-audit-detail-panels/before) and [after](ui-audit-detail-panels/after),
or side by side below (before on top, after underneath).

![Findings: cache, dev project, installed app, rescan required](ui-audit-detail-panels/findings.png)

![Startups: optional, review, system entry, disabled](ui-audit-detail-panels/startups.png)

## The short version

The panels don't feel like one product for four reasons:

1. **Every block chose its own style.** There are three kinds of secondary
   button, four kinds of box and four text styles for prose and captions, set
   inline in two files.
2. **Position depends on the item.** The same button is full width at the
   bottom, small at the right or on its own row, depending on what is selected.
3. **Colour means two things.** Green is both "Safe" and "On"; amber fills both
   the main button and the background of the blue Optional badge.
4. **Two layout faults make it look worse than it was designed.** The switch is
   stretched by a global button rule, and the panel's height is over-measured.

## Inventory

### Verdict

| Where | Text | Box | Fill |
|---|---|---|---|
| Findings list | `SAFE`, `OPTIONAL` … | 22px, as wide as its text | verdict's soft colour |
| Startups list | `OPTIONAL AT STARTUP` | 22px, fixed 230px column | amber under blue text |
| Findings panel | `OPTIONAL` | badge inside a second, verdict-coloured box | amber under blue text |
| Startups panel | `OPTIONAL` | badge inside a second, verdict-coloured box | amber under blue text |

Confidence in the Findings panel is four coloured bars **and** the words
"Confidence: verified". The bars repeat the words, and a full green meter beside
a badge that already says Safe is the third statement of one fact. Startups has
no confidence data, so it shows the basis for the verdict as text.

### Text

| Role | Lists / Quick Cleanup | Findings panel | Startups panel |
|---|---|---|---|
| Item name | Inter 13–14 bold | JetBrains Mono 15 bold | JetBrains Mono 15 bold |
| Kind of item | – | Mono 11, dim | Mono 12, **bright** |
| Path, facts | Mono 10 | Mono 11, faint | Mono 11, faint |
| Explanation | Inter 12 | **Mono 12** | **Mono 12** |
| Author label ("Podbye rules") | – | Mono 11 | Mono 10 |
| Pane title | Silkscreen 9 | Mono 11 bold | Mono 11 bold |
| Section header | Silkscreen 8–9 | Mono 11 bold | Mono 11 bold |
| Heading *inside* a section | – | Mono 11 bold (same as its parent) | – |

### Boxes

| Block | Border | Side padding |
|---|---|---|
| Verdict | verdict colour | 10 |
| On/off (Startups) | green when on | 10 |
| Contents, duplicates | `border` | 10 |
| Parts | `border_alt` | 10 |
| Why | none | 0 |
| Actions | none | 0 |

Outer margin is 12px in Findings and 8px in Startups.

### Buttons

| Button | Size | Text | Place |
|---|---|---|---|
| Main action | full × 42 | 11px | bottom |
| Move to Recycle Bin, not the main action | full × 40 | 11px, red outline | under *everything*, after Keep |
| Run uninstaller | 103 × 40 | 11px, yellow outline | right end of the Keep row |
| Open, Copy, Keep (Findings) | × 40 | 11px, bright | two rows |
| Open, Copy, Task Manager (Startups) | × 36 | 10px, dim | two rows |
| Ask AI | × 36 | 11px, accent, 3px corners | own row |
| Quick Cleanup main / secondary | × 44 / 40 | 12 / 11px | top right / inline |

Styles ask for 5–6px padding. The buttons come out 36–42px tall anyway, because
the global rule adds `min-height: 28px`.

### Switch

Written as 52 × 28, drawn as **52 × 44**.

## What is wrong

### Same meaning, different look

- **Item name:** Inter in the list, monospace in the panel, 10px away from it.
- **Optional:** two labels on one screen (list and panel).
- **Secondary button:** three styles for Open in Explorer and its neighbours.
- **Explanation text:** Inter in Quick Cleanup, monospace in the panels.
- **Pane titles:** "APPS & FOLDERS" and "SELECTED ITEM" are the same level, side
  by side, in different fonts.

### Different meaning, same look

- **Green:** Safe and On. AnyDesk shows a green ON box directly above a yellow
  Review box, which reads as two verdicts.
- **Section header and the heading inside it:** identical, so "WHAT WILL HAPPEN"
  and "WILL BE MOVED TO RECYCLE BIN" look like two sections.
- **Switch label:** AnyDesk's switch is on and labelled "Disable at startup". The
  label names the click and the switch shows the state, so together they say the
  opposite of the truth. This is the worst single fault in the audit.

### Heavier than it matters

- **The verdict box** is the widest thing in the panel after the main button and
  holds one badge.
- **Recycle Bin, said four times** on a cache: header, heading, sentence, button.
- **Ask AI** has more contrast than the reason it sits under.
- **Red outline button** on a Review item is full width and alone at the bottom,
  which makes the discouraged action the last and strongest thing on the page.

### Lighter than it matters

- **The rescan reason and the too-big-for-the-bin warning** are 11px lines placed
  above a button they are not about ("Scan again", "Open in Explorer"). The
  button they do describe is three rows further down.

## Your starting points, checked

| You noticed | Is it the cause? |
|---|---|
| "Scan again" repeats the banner | **Yes, but the banner can't do it.** It has a badge that reads SCAN AGAIN and no button, so the panel holds the only control. The button belongs in the banner, once. |
| Empty space from sections pinned to the bottom | **Half.** The spacer is real. The panel is also given too much height: 815px for content that needs 741px (project), because wrapped text is measured at a narrow width. That is why there is a gap *and* a scrollbar at the same time. Moving the spacer alone would leave dead space at the bottom. |
| Quick and detailed answers in one framed block | **Agree on the frame.** They already share one place, because Podbye stores one answer per item and the detailed one replaces the quick one. Startups also cuts every answer to about 220 characters, so a detailed look there loses most of its text. |
| Switch too thick | **Yes, and it is a bug.** 28px was asked for; the global button rule makes it 44px. The dark knob on a green track then reads as a hole. |
| Badge looks like it is from another window | **Yes:** other label, second box around it, and an amber fill that belongs to no verdict. The fill is wrong in the lists too. |
| Buttons differ in place and size per item | **Yes.** The cause is that three places can hold an action: above the utility row, inside it, and below it. |

### Where I disagree

- **List and panel badges should not become identical in width.** The Startups
  list keeps its badges in a fixed column so they line up in every language. The
  panel takes the list's label, height, colours and fill, but is as wide as its
  text.
- **"Optional at startup" stays.** It is long, but the list, the filter and the
  summary card all use it. The panel was the odd one out, so the panel changes.
- **Section headers do not go back to the pixel font,** although Quick Cleanup
  uses it. It is the small, low-contrast style you asked to get away from. Only
  the pane title follows the list, because the two sit side by side.

## Proposal

### One layout rule

> **One column, read top to bottom, nothing pinned. Facts have no frame; the
> reasons and the action each get one card. Everything you can do about the
> verdict is inside the action card. Everything else is the row under it.**

```
[ ] Name                         Facts: no frame
Kind
Path
Size · files · updated
┌ Starts with Windows ───────┐   Startups only
│ ON                  [ o—]  │   switch here for Safe / Optional
└────────────────────────────┘
[BADGE]  how sure
┌ WHY  author        [Ask AI]┐
│ Reason                     │
│ Advice, explanation        │
└────────────────────────────┘
┌ WHAT WILL HAPPEN ──────────┐   or WHAT'S INSIDE
│ preview                    │
│ one line about the button  │
│ [      Main action       ] │
│ [      Other action      ] │
└────────────────────────────┘
[Open] [Copy path] [Keep]
```

The line about a button sits directly above that button.

### One set of components

| Component | Rule |
|---|---|
| **Title** | Inter 16 bold, as in the lists |
| **Fact lines** | Mono 11; kind and figures dim, path faint |
| **Badge** | the shared badge, no box around it; Optional gets its own soft fill |
| **Verdict caption** | Mono 11 dim: confidence, or the basis where there is none. No bars |
| **Card** | one fill, one border, 12px padding. Never a card in a card |
| **Section header** | Mono 11 bold; an inner heading is Mono 10 regular |
| **Prose** | Inter: 13 semi-bold reason, 12 dim advice, 12 explanation |
| **Card button** | full width, one height. Main (accent), other (neutral), destructive (red text, faint border) |
| **Small button** | one height, 11px: the utility row; Ask AI is the same size in accent |
| **Switch** | 38 × 20, outlined like the app's checkboxes, accent when on, labelled with the state |

### Colour

- **Verdict colours** only on the badge and on a warning line.
- **Accent** only on the main button, Ask AI and a switch that is on.
- **On/off** is stated in the normal text colour and by size.

## What was built

The components are in [`app/widgets/detail.py`](../app/widgets/detail.py); the
switch and the Ask AI style are in `app/widgets/controls.py`. Both panels use
them, and neither sets its own text or button styles any more.

| Before | After |
|---|---|
| Verdict in a badge, a tinted box and four bars | One badge and one line of text |
| Startups: "OPTIONAL" in the panel, "OPTIONAL AT STARTUP" in the list | The list's label in both |
| Preview and buttons pinned to the bottom | Everything follows from the top; the panel is as tall as its text |
| Uninstaller small, at the right | Main action, full width. It is never offered together with the Recycle Bin, so they don't compete |
| Discouraged removal at the very end | In the action card, under the main action, with its warning directly above it |
| "Scan again" in the panel | In the banner. The panel keeps the disabled button and the one-line reason |
| Rescan replaced every main action | Only removal is disabled; looking at a project's parts still works |
| 52 × 44 switch, green, labelled "Disable at startup" | 38 × 20 switch in the accent colour, labelled "Starts with Windows" |
| "Change in Task Manager" on every entry | Only where Podbye has no switch; the page header has the same button |
| Startups answers cut at about 220 characters | Shown whole |
| Kept item showed a confidence for a verdict that wasn't there | Badge only |

### Left alone, on purpose

- **Startups list badge width.** It is a column, as explained above.
- **The summary card "Optional at startup"** draws its number in amber, not in
  the Optional blue. It is outside the two panels.
- **Quick Cleanup's 8px headers,** and its line "Items go to the Recycle Bin and
  can be restored from there", which promises more than the panels now do.
- **The amber "Open in Explorer"** on items to review. It is a strong button for
  a mild action, but the approved design gives each panel one main action.
- **The checkbox next to the name** stays in Findings only. Startups has nothing
  to select.
