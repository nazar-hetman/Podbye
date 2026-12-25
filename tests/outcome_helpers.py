"""Shared outcome-accounting invariants for cleanup-result tests.

Every member a run was asked about must be classified exactly once across the
primary outcome buckets, and an uncertain fate is a failure, never an untouched
file: ``unverified`` is a subset of ``failed``, and while any item is
unverified no permanent-deletion offer may survive. Checking the same
invariants in every accounting test keeps one path's regression from hiding
behind another's.
"""

# Buckets that classify each member's primary outcome. A path belongs to at
# most one of them; together they must cover every member of the run.
PRIMARY_BUCKETS = (
    "succeeded",
    "failed",
    "in_use",
    "skipped_protected",
    "skipped_kept",
    "skipped_cloud",
    "skipped_not_recyclable",
    "unattempted",
)


def _members_of(value):
    return set(value) if isinstance(value, dict) else set(value)


def assert_outcome_accounting(result, members):
    """Assert the accounting invariants for one cleanup run.

    ``members`` is every path the run was asked to classify, spelled the way
    the engine stores them. Fails on the first invariant it breaks, naming the
    offending paths.
    """
    members = {str(p) for p in members}
    seen = set()
    for name in PRIMARY_BUCKETS:
        paths = _members_of(getattr(result, name))
        duplicates = paths & seen
        assert not duplicates, (
            f"{sorted(duplicates)} counted in more than one primary bucket")
        seen |= paths
    assert seen == members, (
        f"unaccounted: {sorted(members - seen)}; "
        f"unexpected: {sorted(seen - members)}")
    # An uncertain fate is a failure, never a file left untouched.
    assert set(result.unverified) <= set(result.failed), (
        f"unverified outside failed: "
        f"{sorted(set(result.unverified) - set(result.failed))}")
    # While any item's fate is uncertain, no permanent-deletion offer survives.
    if result.unverified:
        assert not result.permanent_candidates, (
            "permanent offers survive an unverified outcome")