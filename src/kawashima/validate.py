"""Schema validator for vault notes.

Checks a note's frontmatter against the schema defined in AGENTS.md:
required fields, enum values, id/filename agreement, entities present in
entities.md, and body length. Used by the pre-commit hook (via --staged)
and by `extract` and `maintain` before it writes a note to disk.

Usage:
    kawashima validate                 # every notes/*.md on disk
    kawashima validate notes/foo.md    # specific files
    kawashima validate --staged        # what git has staged, for the hook
"""
import datetime
import re
import subprocess
import sys
from pathlib import Path

import yaml

from .paths import ENTITIES_FILE, NOTES_DIR, VAULT

VALID_TYPES = {"fix", "fact", "decision", "reference"}
VALID_SOURCES = {"claude-code", "claude-chat", "manual"}
VALID_CONFIDENCE = {"high", "medium"}
REQUIRED_FIELDS = [
    "id", "type", "entities", "tags", "created", "updated",
    "source", "confidence", "superseded_by",
]
MAX_BODY_LINES = 15

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"\A---\n(.*?\n)---[ \t]*\n?(.*)\Z", re.DOTALL)
WIKILINK_RE = re.compile(r"^\[\[([a-z0-9][a-z0-9-]*)\]\]$")


def strip_wikilink(value):
    """Return the bare entity name for a '[[name]]' wikilink string, or the
    value unchanged if it isn't wikilink-wrapped. Lets entities.md-lookup
    accept both the canonical `[[name]]` form (pipeline-authored notes) and
    the bare `name` form (pre-migration notes, hand-written notes)."""
    if isinstance(value, str):
        m = WIKILINK_RE.match(value.strip())
        if m:
            return m.group(1)
    return value


def to_wikilink(name):
    """Wrap a bare entity name as an Obsidian wikilink. A value already in
    wikilink form, or not a plain-name string, is returned unchanged."""
    if isinstance(name, str) and WIKILINK_RE.match(name.strip()) is None \
            and re.match(r"^[a-z0-9][a-z0-9-]*$", name.strip()):
        return f"[[{name.strip()}]]"
    return name


def _is_iso_date(val):
    """True for a 'YYYY-MM-DD' string, or a date PyYAML auto-parsed from
    one (but not a datetime — that means a time component was present)."""
    if isinstance(val, str):
        return bool(DATE_RE.match(val))
    if isinstance(val, datetime.datetime):
        return False
    return isinstance(val, datetime.date)


def entities_from_text(text):
    return set(re.findall(r"`([a-z0-9][a-z0-9-]*)`", text))


def load_entities():
    return entities_from_text(ENTITIES_FILE.read_text(encoding="utf-8"))


def validate_note_content(text, filename_stem, entities):
    """Return a list of human-readable error strings for one note's text.
    Empty list means the note is valid."""
    errors = []

    m = FRONTMATTER_RE.match(text)
    if not m:
        return ["missing or malformed frontmatter block "
                "(expected a leading '---' ... '---' block)"]
    fm_text, body = m.groups()

    try:
        data = yaml.safe_load(fm_text)
    except yaml.YAMLError as e:
        return [f"frontmatter: invalid YAML — {e}"]

    if not isinstance(data, dict):
        return ["frontmatter: did not parse to a mapping"]

    for field in REQUIRED_FIELDS:
        if field not in data:
            errors.append(f"missing required field '{field}'")
    if errors:
        # Remaining checks assume the fields exist; report what we have.
        return errors

    note_id = data["id"]
    if not isinstance(note_id, str) or not ID_RE.match(note_id):
        errors.append(f"id: '{note_id}' must match "
                       "'<YYYY-MM-DD>-<kebab-case-slug>'")
    elif filename_stem is not None and note_id != filename_stem:
        errors.append(f"id: '{note_id}' does not match filename "
                       f"'{filename_stem}.md'")

    if data["type"] not in VALID_TYPES:
        errors.append(f"type: '{data['type']}' must be one of "
                       f"{sorted(VALID_TYPES)}")

    ents = data["entities"]
    if not isinstance(ents, list) or not ents:
        errors.append("entities: must be a non-empty list")
    else:
        for e in ents:
            if strip_wikilink(e) not in entities:
                errors.append(f"entities: '{e}' not present in entities.md")

    if not isinstance(data["tags"], list):
        errors.append("tags: must be a list")

    for field in ("created", "updated"):
        val = data[field]
        if not _is_iso_date(val):
            errors.append(f"{field}: '{val}' must be an ISO date "
                           "(YYYY-MM-DD)")

    if data["source"] not in VALID_SOURCES:
        errors.append(f"source: '{data['source']}' must be one of "
                       f"{sorted(VALID_SOURCES)}")

    if data["confidence"] not in VALID_CONFIDENCE:
        errors.append(f"confidence: '{data['confidence']}' must be one of "
                       f"{sorted(VALID_CONFIDENCE)}")

    sb = data["superseded_by"]
    if sb is not None and not isinstance(sb, str):
        errors.append("superseded_by: must be a note id string or null")

    body_stripped = body.strip("\n")
    line_count = len(body_stripped.splitlines()) if body_stripped else 0
    if line_count > MAX_BODY_LINES:
        errors.append(f"body: {line_count} lines, must be "
                       f"{MAX_BODY_LINES} or fewer")

    return errors


def validate_path(path, entities):
    text = path.read_text(encoding="utf-8")
    return validate_note_content(text, path.stem, entities)


def staged_note_paths():
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM",
         "--", "notes/*.md"],
        cwd=VAULT, capture_output=True, text=True, check=True,
        encoding="utf-8",
    ).stdout
    return [line for line in out.splitlines() if line]


def validate_staged(rel_path, entities):
    text = subprocess.run(
        ["git", "show", f":{rel_path}"],
        cwd=VAULT, capture_output=True, text=True, check=True,
        encoding="utf-8",
    ).stdout
    stem = Path(rel_path).stem
    return validate_note_content(text, stem, entities)


def main(argv):
    entities = load_entities()
    ok = True

    if argv and argv[0] == "--staged":
        rel_paths = staged_note_paths()
        if not rel_paths:
            print("no staged notes to validate")
            return 0
        for rel_path in rel_paths:
            errors = validate_staged(rel_path, entities)
            if errors:
                ok = False
                for err in errors:
                    print(f"{rel_path}: {err}")
        return 0 if ok else 1

    if argv:
        paths = [Path(p) for p in argv]
    else:
        paths = sorted(NOTES_DIR.glob("*.md"))

    if not paths:
        print("no notes to validate")
        return 0

    for path in paths:
        errors = validate_path(path, entities)
        if errors:
            ok = False
            for err in errors:
                print(f"{path}: {err}")

    return 0 if ok else 1

