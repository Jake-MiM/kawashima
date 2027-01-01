"""Each of these guards against something that went wrong on a real vault."""
import pytest

A, B, C = "2026-01-01-alpha-note", "2026-01-02-beta-note", "2026-01-03-gamma-note"


def test_malformed_edit_is_dropped_without_losing_the_good_ones(vault):
    vault.note(A)
    vault.maintain({"summary": "tidied", "fixes": [
        {"id": A, "field": "entities", "new_value": "added [[git]]"},
        {"id": A, "field": "tags", "new_value": ["kept"]}]})
    data, _ = vault.read(A)
    assert data["entities"] == ["[[home-server]]"]
    assert data["tags"] == ["kept"]
    assert "NOT APPLIED: 1 edit(s) skipped" in vault.last_message()


def test_empty_body_cannot_wipe_a_note(vault):
    vault.note(A, body="Important.")
    vault.maintain({"fixes": [{"id": A, "field": "body", "new_value": None}]})
    assert vault.read(A)[1] == "Important."


def test_entity_refs_add_to_what_is_there(vault):
    vault.note(A)
    vault.maintain({
        "entities_added": [{"name": "backups", "description": "Backup jobs."}],
        "entity_refs": [{"name": "backups", "notes": [A]},
                        {"name": "made-up", "notes": [A]}]})
    assert vault.read(A)[0]["entities"] == ["[[home-server]]", "[[backups]]"]
    assert (vault.path / "entities" / "backups.md").exists()


def test_model_cannot_set_dates_or_confidence(vault):
    vault.note(A)
    vault.maintain({"fixes": [
        {"id": A, "field": "updated", "new_value": "2099-01-01"},
        {"id": A, "field": "confidence", "new_value": "medium"}]})
    data, _ = vault.read(A)
    assert (data["updated"], data["confidence"]) == ("2026-01-01", "high")


def test_merge_folds_notes_together(vault):
    vault.note(A), vault.note(B)
    vault.maintain({"merge": [{"survivor": A, "absorbed": [B], "new_body": "Both."}]})
    assert vault.read(A)[1] == "Both."
    assert vault.read(B)[0]["superseded_by"] == A


def test_rejected_merge_does_not_hide_the_absorbed_note(vault):
    vault.note(A), vault.note(B)
    vault.maintain({
        "merge": [{"survivor": A, "absorbed": [B], "new_body": "Both."}],
        "fixes": [{"id": A, "field": "type", "new_value": "nonsense"},
                  {"id": B, "field": "tags", "new_value": ["kept"]}]})
    assert vault.read(A)[1] == "A fact."
    data, _ = vault.read(B)
    assert (data["superseded_by"], data["tags"]) == (None, ["kept"])


def test_overlong_merge_is_skipped(vault):
    vault.note(A), vault.note(B)
    vault.maintain({"merge": [{"survivor": A, "absorbed": [B],
                               "new_body": "\n".join(["line"] * 16)}]})
    assert vault.read(B)[0]["superseded_by"] is None


def test_truncated_reply_fails_loudly_and_changes_nothing(vault):
    vault.note(A)
    with pytest.raises(SystemExit):
        vault.maintain('{"supersede": [{"id": ')
    assert vault.last_message() == "setup"


def batches(vault, notes_cap=40):
    m = vault.load("maintain")
    return m.pack_batches(m.load_all_notes(), 0, 200_000, notes_cap)


def test_grouping_ignores_what_every_note_shares(vault):
    """One entity on every note once chained a whole vault into one batch."""
    for topic in range(6):
        for i in range(15):
            vault.note(f"2026-01-01-t{topic}-{i}", ("home-server", f"topic-{topic}"))
    result = batches(vault)
    assert sorted(i for b in result for i in b) == sorted(vault.load("maintain").load_all_notes())
    assert all(len(b) <= 40 for b in result)
    for topic in range(6):
        assert sum(any(f"-t{topic}-" in i for i in b) for b in result) == 1


def test_linked_notes_are_seen_together(vault):
    for i in range(50):
        vault.note(f"2026-01-01-filler-{i}", ("home-server",))
    vault.note(A, ("git",), superseded_by=C)
    vault.note(C, ("home-server",))
    assert any(A in b and C in b for b in batches(vault))
