"""A folder's content type is the kind that holds most of its bytes.

_classify_by_content asked each kind in turn whether it cleared its own bar
and returned the first that did, so the answer depended on the order of the
questions, not on the folder:

* a 4 GB .zip beside a few small files got no type at all — archives were
  only ever counted, never weighed;
* ten small photos beside nine 100 MB PDFs were a "photo collection", because
  images are asked about before documents and won on count;
* 300 one-megabyte photos beside three 10 GB videos were a "photo collection"
  too, 97% of the folder's bytes being video.

Each kind still has to clear its own bar; among the kinds that do, the one
holding the most bytes names the folder.
"""
from app.services.entity_detector import _classify_by_content, detect_entities
from tests.treebuild import mkdir, mkfile

KB = 1024
MB = 1024 * KB
GB = 1024 * MB
DIR = "T:/scan/stuff"


def _files(*groups):
    out = []
    for stem, ext, count, size in groups:
        out += [mkfile(f"{DIR}/{stem}{i}{ext}", size) for i in range(count)]
    return out


def test_one_big_archive_beside_small_files_is_an_archive_folder():
    files = [mkfile(f"{DIR}/backup.zip", 4 * GB),
             mkfile(f"{DIR}/settings.ini", 2 * KB),
             mkfile(f"{DIR}/notes.nfo", 3 * KB),
             mkfile(f"{DIR}/state.dat", 40 * KB),
             mkfile(f"{DIR}/LICENSE", 1 * KB)]
    assert _classify_by_content(files) == "archive_group"


def test_one_big_archive_beside_small_text_files_is_not_documents():
    files = _files(("readme", ".txt", 5, 4 * KB)) + [
        mkfile(f"{DIR}/disk-image.7z", 4 * GB)]
    assert _classify_by_content(files) == "archive_group"


def test_documents_that_outweigh_the_photos_name_the_folder():
    files = _files(("img", ".jpg", 10, 1 * MB), ("scan", ".pdf", 9, 100 * MB))
    assert _classify_by_content(files) == "document_folder"


def test_photos_that_outweigh_the_documents_still_name_the_folder():
    files = _files(("img", ".jpg", 10, 100 * MB), ("note", ".pdf", 9, 1 * MB))
    assert _classify_by_content(files) == "photo_collection"


def test_videos_that_outweigh_many_photos_name_the_folder():
    files = _files(("img", ".jpg", 300, 1 * MB), ("clip", ".mp4", 3, 10 * GB))
    assert _classify_by_content(files) == "video_collection"


def test_a_folder_of_photos_with_a_few_small_documents_stays_photos():
    files = _files(("img", ".jpg", 40, 5 * MB), ("note", ".txt", 3, 2 * KB))
    assert _classify_by_content(files) == "photo_collection"


def test_one_archive_does_not_turn_a_source_tree_into_an_archive_folder():
    """The failure the plurality fallback documents: weighing by bytes once
    called a folder of repositories an archive collection because of one big
    archive. Bytes alone must not outvote a folder that is clearly code."""
    files = _files(("mod", ".py", 150, 6 * KB), ("cfg", ".json", 40, 2 * KB))
    files.append(mkfile(f"{DIR}/dataset-dump.zip", 20 * GB))
    assert _classify_by_content(files) != "archive_group"


def test_bytes_never_make_a_folder_a_log_folder_ahead_of_another_kind():
    """log_folder can be Safe. Picking by bytes must not let it win over a
    kind that cleared its own bar, which the old order never allowed."""
    files = _files(("app", ".log", 12, 50 * MB), ("data", ".db", 8, 1 * MB))
    assert _classify_by_content(files) == "database"


def test_a_big_archive_folder_offers_only_the_archive_itself():
    """Through the whole detector: the folder is labelled by its archive, and
    cleanup reaches only that archive, never the small files beside it."""
    root = "T:/scan"
    findings = [mkdir(root), mkdir(DIR),
                mkfile(f"{DIR}/backup.zip", 4 * GB),
                mkfile(f"{DIR}/settings.ini", 2 * KB),
                mkfile(f"{DIR}/state.dat", 40 * KB)]
    entities = detect_entities(findings, root, log_fn=lambda _m: None)
    subject = next(e for e in entities
                   if e.path.replace("\\", "/").rstrip("/").lower()
                   == DIR.lower())
    assert subject.entity_type == "archive_group"
    assert subject.risk != "Safe"
    assert [p.replace("\\", "/") for p in subject.removable_file_paths] == [
        f"{DIR}/backup.zip"]
