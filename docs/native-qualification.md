# Windows qualification

`.github/workflows/qualify.yml` runs these checks on a disposable GitHub machine
(Windows Server), whenever cleanup, the installer or the saved data change, or by hand.

## Cleanup on each file system

`tools/qualify_volumes.ps1` creates a small VHDX disk for each file system, really
cleans up on it through Podbye's own code (`tools/qualify_volume.py`), and removes
the disk. It covers recycling a file and a folder, the bytes in the bin, the space
gained, files replaced or edited after the scan and after approval, a file in use, a
bin that is off or too small, permanent deletion, hard links and duplicates.

| Fixed volume | Receipt checked by Podbye | Result |
| --- | --- | --- |
| NTFS | Same volume, file ID and size | Passed |
| exFAT | Recycled volume and size, original path and size from Windows, source absent | Passed, with the limit below |
| FAT | Same record checks | Passed, with the limit below |
| FAT32 | Same record checks | Passed, with the limit below |
| ReFS | Same record checks | Passed. Windows returns the space up to half a minute later |

**Limit on exFAT, FAT and FAT32.** They have no time of last change. A file edited
after the scan that keeps its size and its date is not noticed. Both confirmations
warn about it. The script reports these cases as `known`.

**A disk that never had a Recycle Bin** has no settings for it yet. Podbye refuses to
clean there and keeps the files.

**Two names of one file in one selected folder.** Recycling the first changes the
second, so Podbye leaves the second in place and says it has changed.

## Upgrade

`tools/upgrade_check.ps1` installs a published release, gives it settings, Keep marks,
two scans and a cleanup through that release's own code, installs the new build while
the old one is open, and compares. Everything survived from beta.9 and beta.8, no old
program files were left, and an unattended uninstall keeps the data.

## Still to do by hand

None of this has run on Windows 10 or on a desktop edition of Windows 11. Use a fresh
account with an empty Recycle Bin and new test files on dedicated volumes, never a
personal drive.

For each volume on Windows 10 22H2 and Windows 11 where supported, record the OS
build, volume type, bin policy, candidate revision and result of each step.

1. Scan synthetic files including Unicode paths. Keep one descendant, select
   another alone, then try a folder with a nested finding. Verify the exact paths
   in the bin and in History. Restore and compare bytes to the originals.
2. Test two files that each fit a small bin but exceed it together. Choose what
   fits and confirm only that subset. Check that the first move is retained.
   With the bin disabled, cancel the separate permanent question. Verify no move.
3. Replace an approved file with a same-size fixture before preflight. Verify
   refusal. Also exercise a replacement between final verification and Shell
   execution. NTFS must detect a different ID. A path and size receipt on the
   other volumes cannot prove object identity in that interval.
4. Test cancellation and an interrupted or missing receipt. Check original paths,
   the bin and History individually. Do not credit uncertain moves as freed bytes.
   Check unsupported, network, cloud and inaccessible locations separately.

The non-destructive receipt matrix in `tests/test_recycle_record_qualification.py`
uses synthetic Windows records. It does not exercise real Shell callbacks or restore.

## Opt-in native receipt probe

Use only on a disposable Windows VM. Point the test process's TEMP and TMP
at a fresh directory on the volume under test. Set `PODBYE_DISPOSABLE_TESTS=1`
and `PODBYE_NATIVE_RECYCLE_FS` to the expected filesystem name for that
process. Run `python -m pytest -s tests/native_recycle_volume.py`.
This manual probe is outside automatic discovery. It really recycles one
new Unicode-named fixture and checks the receipt, reported bytes and untouched
sibling. It does not empty the bin. Verify restoration separately in step 1.
A skipped probe does not qualify a volume.
