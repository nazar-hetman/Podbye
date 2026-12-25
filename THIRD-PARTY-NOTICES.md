# Third-party notices

Podbye bundles the components below. Each is used under its own license, which
applies to that component. Podbye's own code is under the GNU GPL, version 3 or
later (see `LICENSE`). Full license texts are in `licenses/`.

---

## Qt for Python (PySide6) — GNU LGPL v3

| | |
|---|---|
| Version | 6.11.1 |
| Copyright | The Qt Company Ltd. and contributors |
| License | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` — Podbye uses it under **LGPL-3.0** |
| Home | <https://www.qt.io/qt-for-python> |

Qt is the one dependency with obligations that shape how Podbye is *built and
shipped*, not just what a notice file says. Using it under the LGPL (rather
than buying a commercial Qt license) means:

1. **Say that Qt is used and is LGPL'd.** This file and the About screen do that.
2. **Ship the license text.** `licenses/` must contain the LGPL v3 and GPL v3
   texts in every distributed build.
3. **The user must be able to replace Qt with their own build.** This is
   LGPL v3 §4(d), and it is the requirement most desktop Python projects get
   wrong. A PyInstaller **one-file** executable packs the Qt DLLs inside the
   `.exe` and unpacks them to a temporary folder at run time — the recipient
   cannot swap in a modified Qt, so that layout does not satisfy §4(d).
   **Podbye therefore ships as a one-folder build**, with the Qt DLLs sitting
   next to the executable as ordinary replaceable files.
4. **No anti-relinking measures.** Don't sign, encrypt or checksum the Qt
   binaries in a way that stops them being replaced.
5. **Provide corresponding source.** `DEPENDENCY-SOURCES.md` contains exact
   source links and replacement instructions; the release workflow provides
   those same source archives next to the binary downloads. Qt's bundled
   third-party notices are in `licenses/qtbase-third-party.txt` and
   `licenses/qtsvg-third-party.txt`. PySide6 includes the LGPL Shiboken runtime.

> Anyone who receives a Podbye build receives the LGPL rights to the Qt parts, and
> nothing in Podbye's own license (GPL-3.0-or-later) restricts them.

---

## psutil — BSD 3-Clause

| | |
|---|---|
| Version | 7.2.2 |
| Copyright | Jay Loden, Dave Daeschler, Giampaolo Rodolà |
| License | BSD 3-Clause — `licenses/psutil-BSD-3-Clause.txt` |
| Home | <https://github.com/giampaolo/psutil> |

Requires the copyright notice, the license text and the disclaimer to travel
with any distribution, source or binary. No other obligations.

---

## Bundled fonts — SIL Open Font License 1.1

All three are under the OFL — `licenses/SIL-Open-Font-License-1.1.txt`.

| Font | Copyright | Reserved Font Name |
|---|---|---|
| Inter | Copyright (c) 2016 The Inter Project Authors — <https://github.com/rsms/inter> | "Inter" |
| JetBrains Mono | Copyright (c) 2020 The JetBrains Mono Project Authors — <https://github.com/JetBrains/JetBrainsMono> | "JetBrains Mono" |
| Silkscreen | Copyright (c) 2001 Jason Kottke — <https://kottke.org/plus/type/silkscreen/> | "Silkscreen" |

The OFL explicitly permits bundling fonts with an application and redistributing
them, including in a commercial product. Two conditions matter here:

- The fonts may not be sold **on their own** (bundling inside Podbye is fine).
- If a font is *modified*, the modified version must not use the Reserved Font
  Name. Podbye ships them unmodified.

---

## Development-only dependencies

Not distributed in a build, listed for completeness: **pytest** (MIT),
**PyInstaller** (GPL v2 with a linking exception that explicitly permits
shipping proprietary or otherwise-licensed applications built with it).

The PyInstaller bootloader does ship in the executable. Its GPL exception
permits this distribution; `licenses/PyInstaller-COPYING.txt` retains its terms.

## Python and native runtime dependencies

Python 3.12 ships under the PSF license and historical terms in
`licenses/Python-PSF.txt`; incorporated-library acknowledgments are retained in
`licenses/Python-third-party.txt`. OpenSSL 3.x (Copyright The OpenSSL Project
Authors) uses Apache 2.0 (`licenses/OpenSSL-Apache-2.0.txt`); Qt's optional ICU
attribution uses the Unicode license (`licenses/ICU-Unicode.txt`); libffi uses MIT
(`licenses/libffi-MIT.txt`). Windows and MSVC runtime DLLs are Microsoft's
redistributable runtime components. They remain subject to Microsoft's terms;
they are not covered by Podbye's license. The permission below allows sharing
Podbye together with them.

pywin32 311 provides Windows COM bindings. Its upstream license and contributor
notices are retained in `licenses/pywin32-LICENSE.txt`.

### Additional permission for Microsoft's runtime libraries

> **Additional permission under GNU GPL version 3 section 7**
>
> If you modify Podbye, or any covered work, by linking or combining it with the
> Microsoft Visual C++ runtime or MFC libraries (such as `MSVCP140*.dll`,
> `VCRUNTIME140*.dll` and `mfc140u.dll`), or modified versions of them, the
> copyright holders of Podbye give you additional permission to convey the
> resulting work. Corresponding Source for a non-source form of such a
> combination shall not include the source code for the parts of those
> libraries. This permission also covers conveying unmodified copies of Podbye
> together with those libraries. The libraries themselves remain under
> Microsoft's terms.

This permission also applies to Podbye 1.0.0-beta.9, which was released before this
text was added.

---

## Checking this file is still true

`requirements.txt` is the source of truth for what ships. When a dependency is
added or upgraded, confirm its license here before releasing:

```
pip install pip-licenses
pip-licenses --with-urls --with-license-file --format=markdown
```
