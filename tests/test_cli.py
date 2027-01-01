import json
import os
import subprocess
import sys
from pathlib import Path

EXAMPLE = Path(__file__).parent.parent / "examples" / "vault"


def run(*args, vault=None, stdin=None):
    env = {**os.environ, **({"KAWASHIMA_VAULT": str(vault)} if vault else {})}
    return subprocess.run([sys.executable, "-m", "kawashima", *map(str, args)],
                          capture_output=True, text=True, input=stdin, env=env)


def conversation(uuid, turns=6, date="2026-03-01"):
    return {"uuid": uuid, "created_at": f"{date}T10:00:00Z", "chat_messages": [
        {"sender": "human" if i % 2 == 0 else "assistant", "text": f"turn {i}"}
        for i in range(turns)]}


def found(note_id, **extra):
    return {"id": note_id, "type": "fact", "entities": ["home-server"],
            "tags": ["t"], "confidence": "high", "body": "A fact.", **extra}


def test_example_vault_is_valid():
    result = run("--vault", EXAMPLE, "validate")
    assert result.returncode == 0, result.stdout


def test_init_twice_keeps_your_files(vault):
    (vault.path / "entities.md").write_text("- `mine` — My thing.\n", encoding="utf-8")
    assert run("init", vault.path).returncode == 0
    assert "`mine`" in (vault.path / "entities.md").read_text(encoding="utf-8")
    assert (vault.path / "entities" / "mine.md").exists()


def test_first_init_leaves_no_pages_for_the_placeholder_entities(vault):
    assert list((vault.path / "entities").iterdir()) == []


def test_every_tool_gets_the_same_rules(vault):
    assert "superseded_by" in (vault.path / "AGENTS.md").read_text(encoding="utf-8")
    assert "@AGENTS.md" in (vault.path / "CLAUDE.md").read_text(encoding="utf-8")


def test_init_refuses_a_folder_inside_another_repo(vault):
    result = run("init", vault.path / "nested")
    assert result.returncode != 0 and "inside another git repo" in result.stderr


def test_commit_hook_refuses_a_malformed_note(vault):
    def commit():
        subprocess.run(["git", "add", "-A"], cwd=vault.path, check=True)
        return subprocess.run(["git", "commit", "-qm", "x"], cwd=vault.path,
                              capture_output=True, text=True)
    vault.note("2026-01-01-good-note")
    assert commit().returncode == 0
    vault.note("2026-01-01-bad-note", entities=("unknown-thing",))
    result = commit()
    assert result.returncode != 0 and "unknown-thing" in result.stdout + result.stderr


def test_extract_writes_notes_once(vault):
    (vault.path / "conversations" / "conversations.json").write_text(json.dumps(
        [conversation("one"), conversation("short", turns=2)]), encoding="utf-8")
    vault.note("2026-01-01-old-fact")
    vault.commit()
    vault.reply_with([found("2026-03-01-new-fact", supersedes="2026-01-01-old-fact"),
                      found("2026-03-01-bad-fact", entities=["unknown-thing"])])
    extract = vault.load("extract")
    assert extract.main([]) == 0
    assert len(vault.requests) == 1                      # the short one cost nothing
    assert vault.read("2026-01-01-old-fact")[0]["superseded_by"] == "2026-03-01-new-fact"
    assert not (vault.path / "notes" / "2026-03-01-bad-fact.md").exists()
    vault.requests = []
    assert extract.main([]) == 0
    assert vault.requests == []                          # nothing is paid for twice


def add_conversations(vault, *conversations):
    (vault.path / "conversations" / "conversations.json").write_text(
        json.dumps(conversations), encoding="utf-8")


def test_extract_picks_up_an_older_conversation_that_arrives_late(vault):
    vault.commit()
    extract = vault.load("extract")
    add_conversations(vault, conversation("new", date="2026-06-01"))
    vault.reply_with([])
    extract.main([])
    add_conversations(vault, conversation("new", date="2026-06-01"),
          conversation("old", date="2026-01-15"))
    vault.reply_with([found("2026-01-15-late-fact")])
    extract.main([])
    assert (vault.path / "notes" / "2026-01-15-late-fact.md").exists()


def test_extract_gives_up_after_three_failures(vault):
    vault.commit()
    add_conversations(vault, conversation("bad"))
    extract = vault.load("extract")
    sent = 0
    for _ in range(5):
        vault.requests = []
        vault.reply_with("not json")
        extract.main([])
        sent += len(vault.requests)
    assert sent == 3


def test_capture_copies_the_transcript(vault, tmp_path):
    source = tmp_path / "s.jsonl"
    source.write_text("{}\n")
    hook = json.dumps({"transcript_path": str(source), "session_id": "../../escape"})
    assert run("capture", vault=vault.path, stdin=hook).returncode == 0
    assert [p.name for p in (vault.path / "conversations").iterdir()] == ["escape.jsonl"]


def test_capture_never_fails(vault):
    assert run("capture", vault=vault.path, stdin="not json").returncode == 0


def test_not_a_vault(tmp_path):
    result = run("--vault", tmp_path, "maintain")
    assert result.returncode != 0 and "is not a vault" in result.stderr
