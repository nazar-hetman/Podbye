# Beta.9 Windows qualification

The release gate remains open until there is evidence from disposable Windows machines.
Use a fresh account with an empty Recycle Bin and newly created test files on
dedicated test volumes. Never use a personal drive or a shared profile. Run the full
CI suite with `PODBYE_DISPOSABLE_TESTS=1` only in that environment.

| Fixed volume | Receipt checked by Podbye | Native status |
| --- | --- | --- |
| NTFS | Same volume, file ID and size | Pending |
| exFAT | Recycled volume and size, original path and size from Windows, source absent | Pending |
| FAT | Same record checks | Pending |
| FAT32 | Same record checks | Pending |
| ReFS | Same record checks | Pending |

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
5. On the disposable machine, verify the packaged beta.8 upgrade preserves
   settings, Keep entries, saved sessions and History. Smoke-test launch and quit.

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
