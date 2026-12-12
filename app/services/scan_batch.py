"""Build findings from the original directory listing, without loading Qt."""
from __future__ import annotations

import os
import sys

from app.models.finding import Finding
from app.services.cleanup_policy import guard_finding
from app.services.file_stamp import scan_stamp


# Windows file-attribute bits that mean "the data is not stored on this disk".
# Cloud sync providers (OneDrive "files on-demand", etc.) leave a placeholder
# whose logical st_size is the full file but whose on-disk footprint is ~0.
# Counting st_size for these is exactly why a scan can report more bytes than
# the volume physically holds. We read st_file_attributes (already returned by
# the os.stat call below — no extra syscall) and treat such files as 0 bytes.
_FILE_ATTRIBUTE_OFFLINE               = 0x00001000
_FILE_ATTRIBUTE_RECALL_ON_OPEN        = 0x00040000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_CLOUD_PLACEHOLDER_MASK = (
    _FILE_ATTRIBUTE_OFFLINE
    | _FILE_ATTRIBUTE_RECALL_ON_OPEN
    | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

# Version-control directories: not descended into - their object stores are
# thousands of files nobody triages - but *recorded*, because their presence
# is what tells the detector that the parent folder is a project.
#
# ".git" used to live in _SKIP_DIRS, which skips before recording. The
# detector's VCS rule therefore never fired: it waits for a .git finding that
# the scan never produced. Measured on a real all-drives scan, zero of 1,327
# entities were detected that way, and seven repositories in one folder went
# unrecognised because only one of them happened to carry requirements.txt.
_VCS_DIRS = {".git", ".hg", ".svn"}


def observe_files(records):
    """Only ordinary files. The coordinator owns Temp policy and traversal."""
    return [make_finding(path, name, st, False, prefix)
            for path, name, st, prefix in records]


def make_finding(path, name, st, is_dir, parent, parent_issue="", policy=None):
    # Intern the two highly-repetitive strings. A C:/ scan holds ~1.8M
    # findings live, but they share only ~326k parent dirs and a few
    # thousand extensions — and dirname()/splitext() hand back a fresh
    # object every call, so each duplicate was paying for its own string.
    # Measured on a real C:/ scan: ~211 MB (15%) saved.
    ext = sys.intern(os.path.splitext(name)[1]) if not is_dir else ""
    # Directories get size 0 at scan time — the entity detector aggregates
    # sizes, so we avoid re-summing children during the walk. Cloud
    # placeholders (OneDrive files-on-demand) report a full logical size but
    # occupy ~0 bytes on disk — count them as 0 so the on-disk total stays
    # honest. st_file_attributes comes free with the stat we already have.
    attrs = getattr(st, "st_file_attributes", 0)
    cloud_only = bool(attrs & _CLOUD_PLACEHOLDER_MASK)
    size = 0 if (is_dir or cloud_only) else st.st_size

    if cloud_only:
        token, issue = "", "placeholder"
    elif is_dir and name.lower() in _VCS_DIRS:
        token, issue = "", "secret_or_vcs"
    elif parent == b"" and parent_issue:
        token, issue = "", parent_issue
    else:
        token, issue = scan_stamp(path, st, parent)
    finding = Finding(
        path=path,
        name=name,
        is_dir=is_dir,
        size_bytes=size,
        extension=ext,
        modified=st.st_mtime,
        accessed=getattr(st, 'st_atime', st.st_mtime),
        parent=sys.intern(os.path.dirname(path)),
        cloud_only=cloud_only,
        scan_token=token,
    )
    guard_finding(finding, policy)
    if issue:
        finding.risk = "Protected"
        finding.policy_code = issue
        finding.risk_reason = "system-critical or protected path"
    return finding
