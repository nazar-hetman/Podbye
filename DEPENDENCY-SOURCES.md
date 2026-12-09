# Source access for bundled libraries

The unmodified Qt, PySide6 and Shiboken libraries bundled with this build are
version **6.11.1**. These sources, including build scripts and bundled third-party
sources, are available without charge from the exact upstream archives:

- [Qt 6.11.1](https://download.qt.io/official_releases/qt/6.11/6.11.1/single/qt-everywhere-src-6.11.1.tar.xz)
- [PySide6 and Shiboken 6.11.1](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.11.1-src/pyside-setup-everywhere-src-6.11.1.tar.xz)

Official Podbye release pages provide copies of these source archives alongside
the binary downloads. If distributing a build yourself, provide the matching
sources alongside your binary; retain these directions and the bundled notices.
The release workflow downloads those archives before it can package/publish.

Qt's build instructions are included in the Qt archive's README and configure
scripts; PySide6's build instructions are in its README and setup.py. Use a
64-bit shared MSVC build compatible with Python 3.12. Quit Podbye, back up the
bundle, and replace the matching DLLs/extensions in `_internal/PySide6` and
`_internal/shiboken6`. Keep their ABI and version compatible. Podbye does not
check library signatures or prevent replacements. Its own license permits
reverse engineering necessary to debug modifications to LGPL libraries;
the restrictions on Podbye's own code do not restrict the libraries' licenses.

Python is distributed under the PSF license (including its historical terms),
OpenSSL under Apache 2.0, ICU under the Unicode license, and libffi under MIT.
Their full notices are in `_internal/licenses`, along with Qt's third-party
attributions and the font/psutil notices. Python 3.12 source is available at
https://www.python.org/downloads/source/; OpenSSL at
https://github.com/openssl/openssl and ICU at https://github.com/unicode-org/icu.

Release maintainers: dependency versions are pinned in `requirements.txt`.
Refresh the texts with `python tools/prepare_release_licenses.py` when changing
the runtime stack, check the actual DLL inventory, and update these directions.
