"""Vault maintenance: supersession, dedup, entity extension, schema rot.

Reads all of notes/ plus entities.md, sends them to the model with the system
prompt from prompts/maintain.md, and applies the returned JSON — supersede / merge / entities_added /
entity_refs / fixes — to the vault. Every touched note is re-validated with
validate.validate_note_content() before it's written, exactly like
extract.py: nothing malformed reaches disk or the pre-commit hook.

Batching: a batch is capped on two axes, not just one — input (the whole
vault must fit under MAX_CHARS_PER_BATCH) and output (a batch can't hold
more than MAX_NOTES_PER_BATCH notes, sized so a worst-case response
enumerating ops for every one of them still fits in MAX_TOKENS). A vault
that fits both caps is sent as a single call. Otherwise related notes are
grouped, and the groups packed into batches, under both caps. Relatedness
is scored per pair from the entities and title words they share, each
weighted by how rare it is in the vault right now — so something half the
notes mention counts for next to nothing, with no list of common entities
to maintain. See build_clusters. Notes already linked by superseded_by are
joined first, so a note is normally seen alongside the one it points at.

A response that fails to parse as the expected JSON is a hard failure —
sys.exit(1), nothing from the run is committed. This runs unattended
(monthly cron); a truncated/malformed response silently treated as "zero
changes" is indistinguishable from a genuinely clean run, which is worse
than a loud failure cron will actually surface.

There is no state.json for maintain.py — unlike extract.py, each run
re-evaluates the whole current vault; that's the intended
design. A hard failure costs nothing beyond a retry.

API cost (see api_batch.py): by default every batch's request goes out
together as one Message Batch at half price, and the run waits for it
(usually under an hour). In that mode each batch sees entities.md as it
was at the start of the run rather than with earlier batches' additions;
entities_added is idempotent, so a repeat proposal is a no-op. An
interrupted run leaves pending-maintain.json behind and the next
run collects that batch instead of paying for a new one. No prompt
caching here: the only shared prefix (maintain.md + entities.md, ~2.5k
tokens) is too small next to each batch's notes and output to be worth it.

See `kawashima maintain --help` for options.
"""
import argparse
import copy
import itertools
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import api_batch, entity_stub, validate
from .paths import ENTITIES_FILE, NOTES_DIR, STATE_DIR, VAULT, prompt_file
from .validate import entities_from_text, validate_note_content

try:
    import anthropic
except ImportError:
    anthropic = None

MAINTAIN_PROMPT_FILE = prompt_file("maintain.md")
ENTITIES_MARKER = "<!-- AUTO-ADDED BELOW THIS LINE -->"

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-opus-5")
# 16000 was too low: on a 123-note vault the response truncated mid-JSON
# (~6.6k chars in) and the run silently reported zero changes. Most of that
# budget goes to thinking, not visible output, on a task this analytical —
# raised substantially, and batch size is now also capped by expected
# output (see MAX_NOTES_PER_BATCH), not just input. High enough that a
# non-streaming call trips the SDK's own >~10min guard, so this call streams.
MAX_TOKENS = 64_000
MAX_CHARS_PER_BATCH = 200_000  # input cap: well under 1M context

# Output cap: a worst-case op (a merge rewriting a note's body) costs on the
# order of a note's own body in output tokens, plus JSON overhead. Budgeting
# ~300 output tokens/note and reserving half of MAX_TOKENS for thinking
# (unpredictable, but real — see above) keeps a batch's worst-case response
# well inside budget rather than sized on input alone.
OUTPUT_TOKENS_PER_NOTE_ESTIMATE = 300
THINKING_RESERVE_FRACTION = 0.5
MAX_NOTES_PER_BATCH = max(
    1,
    int(MAX_TOKENS * (1 - THINKING_RESERVE_FRACTION) / OUTPUT_TOKENS_PER_NOTE_ESTIMATE),
)

REQUEST_INTERVAL_SECONDS = 1.0   # --live only
PENDING_FILE = STATE_DIR / "pending-maintain.json"

# Fields maintain.md itself says not to touch (its own "What not to touch"
# section) — enforced here too, not just trusted from the prompt.
BLOCKED_FIX_FIELDS = {"confidence", "created", "id"}

ENTITY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Sentinel for "this note's subject no longer exists" (prompts/maintain.md
# 'Orphans and rot') — a valid superseded_by value that is deliberately not
# a note id, so link-health checks must not treat it as dangling.
RETIRED_SENTINEL = "retired"


class MaintainError(Exception):
    pass


# ---------------------------------------------------------------------------
# Loading the vault.
# ---------------------------------------------------------------------------

def load_all_notes():
    """dict: id -> {"data": dict, "body": str, "path": Path, "raw_text": str}"""
    notes = {}
    if not NOTES_DIR.exists():
        return notes
    for path in sorted(NOTES_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        m = validate.FRONTMATTER_RE.match(text)
        if not m:
            print(f"warning: {path}: malformed frontmatter, excluded from "
                  "maintenance", file=sys.stderr)
            continue
        fm_text, body = m.groups()
        data = yaml.safe_load(fm_text)
        if not isinstance(data, dict):
            print(f"warning: {path}: frontmatter did not parse to a mapping, "
                  "excluded", file=sys.stderr)
            continue
        notes[path.stem] = {
            "data": data,
            "body": body.strip("\n"),
            "path": path,
            "raw_text": text,
        }
    return notes


# ---------------------------------------------------------------------------
# Batching — group related notes, then first-fit-decreasing packing.
# ---------------------------------------------------------------------------

def note_features(note_id, rec):
    """What a note is about, for relatedness: its entities and the words of
    its title (the id without its date)."""
    entities = {("entity", validate.strip_wikilink(e))
                for e in rec["data"].get("entities") or []}
    title = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", note_id)
    return entities | {("word", w) for w in title.split("-") if len(w) > 2}


def related_pairs(notes):
    """(id, id) for every two notes that share a feature, most related first.
    Cosine similarity with inverse-document-frequency weights: a feature's
    weight falls to zero as it approaches being in every note."""
    features = {i: note_features(i, rec) for i, rec in notes.items()}
    having = {}
    for note_id, feats in features.items():
        for f in feats:
            having.setdefault(f, []).append(note_id)
    weight = {f: math.log(len(notes) / len(ids)) for f, ids in having.items()}
    norm = {i: math.sqrt(sum(weight[f] ** 2 for f in feats))
            for i, feats in features.items()}

    score = {}
    for f, ids in having.items():
        if weight[f] == 0:
            continue
        for pair in itertools.combinations(sorted(ids), 2):
            score[pair] = score.get(pair, 0.0) + weight[f] ** 2
    return sorted(score, key=lambda p: (-score[p] / (norm[p[0]] * norm[p[1]]), p))


def build_clusters(notes, max_chars, max_notes):
    """Join notes pair by pair, superseded_by links first and then most
    related first, refusing any join that would push a group over either cap.
    The caps are what stop chains of loosely related notes from swallowing
    the vault."""
    cluster_of = {i: [i] for i in notes}
    size = {i: len(rec["raw_text"]) for i, rec in notes.items()}

    links = [(i, rec["data"].get("superseded_by")) for i, rec in sorted(notes.items())
             if rec["data"].get("superseded_by") in notes]
    for a, b in itertools.chain(links, related_pairs(notes)):
        ca, cb = cluster_of[a], cluster_of[b]
        if (ca is cb or len(ca) + len(cb) > max_notes
                or sum(size[i] for i in ca) + sum(size[i] for i in cb) > max_chars):
            continue
        ca.extend(cb)
        for i in cb:
            cluster_of[i] = ca
    return list({id(c): c for c in cluster_of.values()}.values())


def pack_batches(notes, entities_len, max_chars, max_notes):
    """First-fit-decreasing on char size, but a batch may not exceed either
    max_chars (input/context) or max_notes (output — see MAX_NOTES_PER_BATCH).
    Groups are held to half a batch, which packs without waste and kept more
    known-related notes together than full-size groups when measured."""
    room = max_chars - entities_len
    clusters = build_clusters(notes, room // 2, max(1, max_notes // 2))
    sized = sorted(
        ((sum(len(notes[i]["raw_text"]) for i in c), c) for c in clusters),
        key=lambda x: (-x[0], x[1]),
    )
    batches = []  # list of [char_size, note_count, [ids]]
    for size, cluster in sized:
        for b in batches:
            if b[0] + size <= room and b[1] + len(cluster) <= max_notes:
                b[0] += size
                b[1] += len(cluster)
                b[2].extend(cluster)
                break
        else:
            batches.append([size, len(cluster), list(cluster)])
    return [ids for _, _, ids in batches]


def build_batches(notes, entities_text):
    total_len = len(entities_text) + sum(len(r["raw_text"]) for r in notes.values())
    total_notes = len(notes)
    if total_len <= MAX_CHARS_PER_BATCH and total_notes <= MAX_NOTES_PER_BATCH:
        return [list(notes.keys())]
    print(f"vault is {total_notes} notes / {total_len} chars, over the "
          f"{MAX_NOTES_PER_BATCH}-note or {MAX_CHARS_PER_BATCH}-char batch "
          "budget — splitting into groups of related notes", file=sys.stderr)
    return pack_batches(notes, len(entities_text), MAX_CHARS_PER_BATCH,
                          MAX_NOTES_PER_BATCH)


# ---------------------------------------------------------------------------
# The API call.
# ---------------------------------------------------------------------------

def build_user_content(entities_text, notes, batch_ids):
    parts = [f"## entities.md\n\n{entities_text}"]
    unreferenced = find_orphan_stubs(notes)
    if unreferenced:
        parts.append("## Unreferenced entities\n\n" + "\n".join(
            f"- {name}" for name in unreferenced))
    parts.append("## Notes")
    for note_id in batch_ids:
        parts.append(f"--- notes/{note_id}.md ---\n{notes[note_id]['raw_text']}")
    return "\n\n".join(parts)


def build_request(system_prompt, user_content):
    """Messages API params for one batch. Live (--live) calls stream these
    rather than a plain messages.create() — at MAX_TOKENS=64000 the SDK's
    own >~10min non-streaming guard would raise ValueError (see
    api_batch.stream_message). Message Batches need neither."""
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_content}],
    }


def parse_maintenance_response(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise MaintainError(
            f"model response was not valid JSON: {e}\n--- raw response ---\n{text}"
        )
    if not isinstance(data, dict):
        raise MaintainError(
            f"model response JSON was not an object (got {type(data).__name__})"
        )
    return data


# ---------------------------------------------------------------------------
# Applying each task type. Each returns the set of note ids it touched.
# Mutations land on the in-memory `notes` dict; nothing is written to disk
# here — the caller validates and writes once, after every task has run.
# ---------------------------------------------------------------------------

def apply_supersede(notes, ops, today_str):
    touched = set()
    for op in ops:
        target = op.get("id")
        new_val = op.get("superseded_by")
        if target not in notes:
            print(f"warning: supersede: unknown note id {target!r}, skipping",
                  file=sys.stderr)
            continue
        if not isinstance(new_val, str) or not new_val:
            print(f"warning: supersede: {target}: superseded_by must be a "
                  "non-empty string, skipping", file=sys.stderr)
            continue
        notes[target]["data"]["superseded_by"] = new_val
        notes[target]["data"]["updated"] = today_str
        touched.add(target)
    return touched


def body_too_long(body):
    return len(body.strip("\n").splitlines()) > validate.MAX_BODY_LINES


def apply_merge(notes, ops, today_str):
    """Returns (touched ids, number of merges skipped, [(survivor, absorbed
    id)] for undo_orphaned_merges)."""
    touched = set()
    skipped = 0
    pairs = []
    for op in ops:
        survivor = op.get("survivor")
        absorbed = op.get("absorbed") or []
        new_body = op.get("new_body")

        if survivor not in notes:
            print(f"warning: merge: unknown survivor id {survivor!r}, skipping",
                  file=sys.stderr)
            skipped += 1
            continue
        if not isinstance(new_body, str) or not new_body.strip():
            print(f"warning: merge into {survivor}: missing/empty new_body, "
                  "skipping", file=sys.stderr)
            skipped += 1
            continue
        if body_too_long(new_body):
            print(f"warning: merge into {survivor}: new_body is over "
                  f"{validate.MAX_BODY_LINES} lines, skipping", file=sys.stderr)
            skipped += 1
            continue

        entities = list(notes[survivor]["data"].get("entities") or [])
        tags = list(notes[survivor]["data"].get("tags") or [])
        valid_absorbed = []
        for a_id in absorbed:
            if a_id == survivor:
                continue
            if a_id not in notes:
                print(f"warning: merge into {survivor}: unknown absorbed id "
                      f"{a_id!r}, skipping that one", file=sys.stderr)
                continue
            valid_absorbed.append(a_id)
            for e in notes[a_id]["data"].get("entities") or []:
                if e not in entities:
                    entities.append(e)
            for t in notes[a_id]["data"].get("tags") or []:
                if t not in tags:
                    tags.append(t)

        if not valid_absorbed:
            print(f"warning: merge into {survivor}: no valid absorbed notes, "
                  "skipping", file=sys.stderr)
            skipped += 1
            continue

        notes[survivor]["data"]["entities"] = entities
        notes[survivor]["data"]["tags"] = tags
        notes[survivor]["data"]["updated"] = today_str
        notes[survivor]["body"] = new_body.strip("\n")
        touched.add(survivor)

        for a_id in valid_absorbed:
            notes[a_id]["data"]["superseded_by"] = survivor
            notes[a_id]["data"]["updated"] = today_str
            touched.add(a_id)
            pairs.append((survivor, a_id))
    return touched, skipped, pairs


def undo_orphaned_merges(notes, originals, pairs, rejected_ids):
    """A merge only lands if its survivor does. Where the survivor was
    rejected, the absorbed notes must stay live, or their content is hidden
    behind a note that never received it. Their other edits are kept.
    Returns the ids put back."""
    undone = set()
    for survivor, a_id in pairs:
        data = notes[a_id]["data"]
        if survivor in rejected_ids and data.get("superseded_by") == survivor:
            data["superseded_by"] = originals[a_id][0].get("superseded_by")
            undone.add(a_id)
    return undone


def apply_entities_added(entities_text, ops, dry_run=False):
    """Returns (new_entities_text, [names actually added]). Also creates the
    entities/<name>.md hub stub for each newly added entity (see
    entity_stub.py) so its `[[name]]` wikilinks never dangle."""
    existing_names = entities_from_text(entities_text)
    lines_to_add = []
    added = []
    for op in ops:
        name = op.get("name")
        description = (op.get("description") or "").strip() or \
            "(no description provided)"
        if not isinstance(name, str) or not ENTITY_NAME_RE.match(name):
            print(f"warning: entities_added: invalid name {name!r}, skipping",
                  file=sys.stderr)
            continue
        if name in existing_names:
            continue  # already present -- idempotent no-op, not an error
        lines_to_add.append(f"- `{name}` — {description}")
        existing_names.add(name)
        added.append(name)
        entity_stub.write_entity_stub(name, description, dry_run=dry_run)

    if not lines_to_add:
        return entities_text, added

    insertion = "\n" + "\n".join(lines_to_add)
    if ENTITIES_MARKER not in entities_text:
        print("warning: entities.md AUTO-ADDED marker not found, appending "
              "at end of file", file=sys.stderr)
        new_text = entities_text.rstrip("\n") + "\n" + insertion.lstrip("\n") + "\n"
    else:
        idx = entities_text.index(ENTITIES_MARKER) + len(ENTITIES_MARKER)
        new_text = entities_text[:idx] + insertion + entities_text[idx:]
    return new_text, added


def apply_entity_refs(notes, ops, entity_set, today_str):
    """Append entities to notes' existing lists. Additive, so the model never
    has to restate (or risk dropping) what a note already references.
    Returns (touched ids, number of edits skipped)."""
    touched = set()
    skipped = 0
    for op in ops:
        name = validate.strip_wikilink(op.get("name"))
        note_ids = op.get("notes")
        if not isinstance(name, str) or name not in entity_set:
            print(f"warning: entity_refs: {name!r} is not in entities.md, "
                  "skipping", file=sys.stderr)
            skipped += 1
            continue
        if not isinstance(note_ids, list):
            print(f"warning: entity_refs: {name}: notes must be a list, got "
                  f"{note_ids!r}, skipping", file=sys.stderr)
            skipped += 1
            continue
        for note_id in note_ids:
            if not isinstance(note_id, str) or note_id not in notes:
                print(f"warning: entity_refs: {name}: unknown note id "
                      f"{note_id!r}, skipping", file=sys.stderr)
                skipped += 1
                continue
            data = notes[note_id]["data"]
            current = list(data.get("entities") or [])
            if name in {validate.strip_wikilink(e) for e in current}:
                continue  # already referenced -- idempotent no-op
            data["entities"] = current + [validate.to_wikilink(name)]
            data["updated"] = today_str
            touched.add(note_id)
    return touched, skipped


def clean_fix_value(field, value):
    """Check one fix's new_value has the right type for its field, so a bad
    value is dropped by itself rather than sinking every other edit to the
    note. Returns the value to store; raises ValueError if it's unusable."""
    if field in ("entities", "tags"):
        if (not isinstance(value, list)
                or not all(isinstance(v, str) and v.strip() for v in value)
                or (field == "entities" and not value)):
            raise ValueError("must be a JSON list of strings")
        if field == "entities":
            return [validate.to_wikilink(v) for v in value]
        return value
    if field == "superseded_by":
        if value is None or value == "null":
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a note id or null")
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError("must be a non-empty string")
    if field == "body":
        if body_too_long(value):
            raise ValueError(f"must be {validate.MAX_BODY_LINES} lines or fewer")
        return value.strip("\n")
    return value


def apply_fixes(notes, ops, today_str):
    """Returns (touched ids, number of edits skipped)."""
    touched = set()
    skipped = 0
    for op in ops:
        note_id = op.get("id")
        field = op.get("field")
        new_value = op.get("new_value")

        if note_id not in notes:
            print(f"warning: fixes: unknown note id {note_id!r}, skipping",
                  file=sys.stderr)
            skipped += 1
            continue
        if field in BLOCKED_FIX_FIELDS:
            print(f"warning: fixes: {note_id}: field {field!r} is not "
                  "editable by maintenance (see prompts/maintain.md 'What "
                  "not to touch'), skipping", file=sys.stderr)
            skipped += 1
            continue
        if field == "updated":
            continue  # the script stamps this itself; the model guesses dates
        if field != "body" and field not in validate.REQUIRED_FIELDS:
            print(f"warning: fixes: {note_id}: unknown field {field!r}, "
                  "skipping", file=sys.stderr)
            skipped += 1
            continue
        try:
            new_value = clean_fix_value(field, new_value)
        except ValueError as e:
            print(f"warning: fixes: {note_id}: {field} {e}, got "
                  f"{new_value!r}, skipping", file=sys.stderr)
            skipped += 1
            continue

        if field == "body":
            notes[note_id]["body"] = new_value
        else:
            notes[note_id]["data"][field] = new_value

        notes[note_id]["data"]["updated"] = today_str
        touched.add(note_id)
    return touched, skipped


# ---------------------------------------------------------------------------
# Note rendering (mirrors extract.py's render_note).
# ---------------------------------------------------------------------------

def render_note(record, body):
    frontmatter = yaml.safe_dump(
        record, sort_keys=False, allow_unicode=True, default_flow_style=False,
    )
    return f"---\n{frontmatter}---\n\n{body.strip(chr(10))}\n"


# ---------------------------------------------------------------------------
# Link-health report — read-only, deterministic, no model call. Runs every
# time (see main()), independent of whether this run changed anything, since
# none of it depends on the maintenance call's result. Report only: each
# case needs judgement the model has already been asked to withhold (see
# prompts/maintain.md 'Bias' — conservative on merges/supersession, and
# entities_added never removes) — an orphan stub might be a legitimate
# standalone entity, a dead link might want a new stub or a corrected
# reference. Nothing here is auto-fixed.
# ---------------------------------------------------------------------------

def find_dead_entity_links(notes):
    """(note_id, entity value) for every entity reference whose
    entities/<name>.md stub doesn't exist. The entity itself being absent
    from entities.md is already caught at write-time by validate.py — this
    catches the narrower case of a stub that's missing, wrong, or deleted."""
    dead = []
    for note_id, rec in sorted(notes.items()):
        for e in rec["data"].get("entities") or []:
            name = validate.strip_wikilink(e)
            if isinstance(name, str) and not entity_stub.entity_stub_path(name).exists():
                dead.append((note_id, e))
    return dead


def find_orphan_stubs(notes):
    """entities/<name>.md stubs that no current note references."""
    if not entity_stub.ENTITY_DIR.exists():
        return []
    referenced = {
        validate.strip_wikilink(e)
        for rec in notes.values()
        for e in (rec["data"].get("entities") or [])
    }
    return [
        path.stem for path in sorted(entity_stub.ENTITY_DIR.glob("*.md"))
        if path.stem not in referenced
    ]


def find_broken_supersession(notes):
    """Human-readable strings for two failure shapes: superseded_by pointing
    at a note id that doesn't exist (RETIRED_SENTINEL is exempt — it's a
    deliberate non-id value), and a supersession chain that loops back on
    itself. A cycle is reported once regardless of which member of the loop
    is walked first."""
    problems = []
    seen_cycle_ids = set()
    for note_id, rec in sorted(notes.items()):
        sb = rec["data"].get("superseded_by")
        if not sb or sb == RETIRED_SENTINEL:
            continue
        if sb not in notes:
            problems.append(f"{note_id}: superseded_by '{sb}' does not exist")
            continue

        chain = [note_id]
        current = sb
        while current and current != RETIRED_SENTINEL:
            if current in chain:
                if current not in seen_cycle_ids:
                    loop = chain[chain.index(current):] + [current]
                    seen_cycle_ids.update(loop)
                    problems.append(f"supersession loop: {' -> '.join(loop)}")
                break
            chain.append(current)
            if current not in notes:
                break  # dangling further down the chain -- reported from
                       # that note's own iteration above
            current = notes[current]["data"].get("superseded_by")
    return problems


def report_link_health(notes):
    dead_links = find_dead_entity_links(notes)
    orphan_stubs = find_orphan_stubs(notes)
    broken_supersession = find_broken_supersession(notes)

    print("=== link health ===")
    if dead_links:
        print(f"  dead entity links ({len(dead_links)}):")
        for note_id, entity in dead_links:
            print(f"    notes/{note_id}.md -> {entity} (no entities/ stub)")
    else:
        print("  dead entity links: none")

    if orphan_stubs:
        print(f"  orphan entity stubs ({len(orphan_stubs)}):")
        for name in orphan_stubs:
            print(f"    entities/{name}.md -- no note references it")
    else:
        print("  orphan entity stubs: none")

    if broken_supersession:
        print(f"  broken supersession ({len(broken_supersession)}):")
        for problem in broken_supersession:
            print(f"    {problem}")
    else:
        print("  broken supersession: none")


# ---------------------------------------------------------------------------
# git commit
# ---------------------------------------------------------------------------

def commit(paths, message):
    rel_paths = [str(p.relative_to(VAULT)) for p in paths]
    subprocess.run(["git", "add", *rel_paths], cwd=VAULT, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=VAULT, check=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="kawashima maintain",
        description="Run vault maintenance over notes/ and entities.md."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Call the model and print every proposed change; write nothing "
             "to disk or git.",
    )
    parser.add_argument(
        "--live", action="store_true",
        help="Call the API directly instead of sending one Message Batch "
             "(full price, results straight away).",
    )
    parser.add_argument(
        "--discard-pending", action="store_true",
        help="Drop an unfinished batch left by an interrupted run instead "
             "of collecting its results.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if anthropic is None:
        sys.exit("the 'anthropic' package is not installed ("
                  "see the README): pip install anthropic")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("warning: ANTHROPIC_API_KEY is not set — relying on another "
              "credential source (ant auth profile, etc.)", file=sys.stderr)
    if not MAINTAIN_PROMPT_FILE.exists():
        sys.exit(f"missing prompt file: {MAINTAIN_PROMPT_FILE}")

    system_prompt = MAINTAIN_PROMPT_FILE.read_text(encoding="utf-8")
    entities_text = ENTITIES_FILE.read_text(encoding="utf-8")

    pending = api_batch.load_pending(PENDING_FILE)
    if pending and args.discard_pending:
        api_batch.clear_pending(PENDING_FILE)
        print(f"discarded pending batch {pending['batch_id']} — its results "
              "won't be used (it is still billed if it ran)")
        pending = None
    if pending and (args.live or bool(pending.get("dry_run")) != args.dry_run):
        kind = "dry-run" if pending.get("dry_run") else "real"
        sys.exit(f"a {kind} message batch from an interrupted run is pending "
                  f"({pending['batch_id']}, submitted {pending['submitted_at']}). "
                  f"Re-run {'with' if pending.get('dry_run') else 'without'} "
                  "--dry-run and without --live to collect it, or add "
                  "--discard-pending to drop it.")

    notes = load_all_notes()
    if not notes:
        print("notes/ is empty, nothing to maintain.")
        return 0

    use_batch = not args.live
    if pending:
        # Resume with the grouping the batch was built from.
        batches = pending["batches"]
        print(f"resuming message batch {pending['batch_id']} (submitted "
              f"{pending['submitted_at']}): {len(batches)} batch(es)")
    else:
        batches = build_batches(notes, entities_text)
    client = anthropic.Anthropic()
    today_str = datetime.now(timezone.utc).date().isoformat()
    usage = api_batch.UsageTotals()

    batch_results = {}        # batch number -> Message Batch result
    if use_batch:
        if pending is None:
            requests = [
                {"custom_id": f"m{n:03d}", "params": build_request(
                    system_prompt, build_user_content(entities_text, notes, ids))}
                for n, ids in enumerate(batches, 1)
            ]
            try:
                pending = api_batch.submit_batch(
                    client, anthropic, requests, PENDING_FILE,
                    {"dry_run": args.dry_run, "model": MODEL,
                     "batches": batches})
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                     anthropic.NotFoundError) as e:
                sys.exit(f"fatal: Claude API rejected the batch "
                          f"({type(e).__name__}): {e}. Check ANTHROPIC_API_KEY "
                          f"/ model access, then retry.")
        raw = api_batch.wait_for_batch(client, anthropic, pending["batch_id"])
        batch_results = {n: raw.get(f"m{n:03d}")
                         for n in range(1, len(batches) + 1)}

    # Pristine copies, so a rejected note can be put back as it is on disk:
    # link health then reports the real vault, not edits that never landed.
    originals = {note_id: (copy.deepcopy(rec["data"]), rec["body"])
                 for note_id, rec in notes.items()}

    touched_notes = set()
    skipped_edits = 0
    merge_pairs = []
    summaries = []
    new_entity_names = []

    for batch_num, batch_ids in enumerate(batches, 1):
        print(f"=== batch {batch_num}/{len(batches)}: {len(batch_ids)} note(s) ===")
        try:
            if use_batch:
                message = api_batch.result_message(batch_results.get(batch_num))
            else:
                message = api_batch.stream_message(client, anthropic, build_request(
                    system_prompt, build_user_content(entities_text, notes, batch_ids)))
                time.sleep(REQUEST_INTERVAL_SECONDS)
            usage.add(message.usage)
            print(f"  {api_batch.usage_line(message.usage)}")
            result = parse_maintenance_response(api_batch.message_text(message))
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                 anthropic.NotFoundError) as e:
            sys.exit(f"fatal: Claude API rejected the request "
                      f"({type(e).__name__}): {e}. Check ANTHROPIC_API_KEY "
                      f"/ model access, then retry.")
        except MaintainError as e:
            # A truncated/malformed response is the worst failure mode for
            # an unattended monthly job: silently treated as "zero changes",
            # it's indistinguishable from a genuinely clean run. Fail loudly
            # instead — nothing from this run gets committed — so cron
            # actually surfaces it rather than a green run that did nothing.
            # The pending batch is dropped too, or every re-run would fetch
            # the same malformed result and fail the same way.
            api_batch.clear_pending(PENDING_FILE)
            sys.exit(f"fatal: batch {batch_num}/{len(batches)}: {e}")
        except Exception as e:
            # Transient (rate limit exhausted, connection failure, a batch
            # request that errored or expired): skip this batch, keep going.
            # Safe here specifically because maintain.py has no state.json —
            # next run re-evaluates the whole vault from scratch regardless,
            # so nothing is silently skipped forever.
            print(f"warning: batch {batch_num}: {e}", file=sys.stderr)
            continue

        before = set(touched_notes)
        touched_notes |= apply_supersede(notes, result.get("supersede") or [],
                                          today_str)
        touched, skipped, pairs = apply_merge(
            notes, result.get("merge") or [], today_str)
        touched_notes |= touched
        skipped_edits += skipped
        merge_pairs += pairs

        entities_text, added = apply_entities_added(
            entities_text, result.get("entities_added") or [], dry_run=args.dry_run)
        if added:
            print(f"  entities_added: {', '.join(added)}")
            new_entity_names.extend(added)

        touched, skipped = apply_entity_refs(
            notes, result.get("entity_refs") or [],
            entities_from_text(entities_text), today_str)
        touched_notes |= touched
        skipped_edits += skipped

        touched, skipped = apply_fixes(notes, result.get("fixes") or [], today_str)
        touched_notes |= touched
        skipped_edits += skipped

        batch_changed_something = bool(touched_notes - before) or bool(added)
        summary = result.get("summary")
        if summary and batch_changed_something:
            summaries.append(str(summary))

    entity_set = entities_from_text(entities_text)
    changed_paths = []
    accepted = 0

    def check(note_id):
        rec = notes[note_id]
        ordered = {field: rec["data"].get(field) for field in validate.REQUIRED_FIELDS}
        text = render_note(ordered, rec["body"])
        return text, validate_note_content(text, note_id, entity_set)

    # Find every rejection before writing anything, so a merge whose survivor
    # fails can be undone on the notes it absorbed.
    rejected_ids = {i for i in touched_notes if check(i)[1]}
    rejected = len(rejected_ids)
    for a_id in sorted(undo_orphaned_merges(notes, originals, merge_pairs,
                                            rejected_ids)):
        print(f"merge undone: notes/{a_id}.md stays live, its survivor was "
              "rejected")
        before, body = originals[a_id]
        now = notes[a_id]
        if now["body"] == body and now["data"] == {**before,
                                                   "updated": now["data"]["updated"]}:
            now["data"] = before  # the merge was its only edit
            touched_notes.discard(a_id)

    for note_id in sorted(touched_notes):
        rec = notes[note_id]
        text, errors = check(note_id)
        if errors:
            label = "reject" if not args.dry_run else "[dry-run] REJECT"
            print(f"{label}: notes/{note_id}.md fails validation after "
                  "maintenance:")
            for err in errors:
                print(f"  {err}")
            rec["data"], rec["body"] = originals[note_id]
            continue

        accepted += 1
        if args.dry_run:
            print(f"[dry-run] WRITE: notes/{note_id}.md")
            print(text.rstrip("\n"))
            print()
        else:
            rec["path"].write_text(text, encoding="utf-8")
            changed_paths.append(rec["path"])

    original_entities_text = ENTITIES_FILE.read_text(encoding="utf-8")
    entities_changed = entities_text != original_entities_text
    if entities_changed:
        if args.dry_run:
            print("[dry-run] entities.md would change to:")
            print(entities_text.rstrip("\n"))
            print()
        else:
            ENTITIES_FILE.write_text(entities_text, encoding="utf-8")

    report_link_health(notes)

    if usage.requests:
        print(usage.summary(MODEL, use_batch))
    # Results are applied (or, in a dry run, printed): done with the batch.
    api_batch.clear_pending(PENDING_FILE)

    if args.dry_run:
        print(f"dry-run: {accepted} note(s) would be written, {rejected} "
              f"rejected by validation, across {len(batches)} batch(es) "
              f"({'entities.md changed' if entities_changed else 'entities.md unchanged'}).")
        return 0

    # The summary is the model's account of what it asked for, so say in the
    # same line when some of that didn't land.
    losses = (f" [NOT APPLIED: {skipped_edits} edit(s) skipped, {rejected} "
              "note(s) rejected — see log]" if skipped_edits or rejected else "")

    if not changed_paths and not entities_changed:
        print(f"Maintenance ran, no changes to commit.{losses}")
        return 0

    paths_to_commit = list(changed_paths)
    if entities_changed:
        paths_to_commit.append(ENTITIES_FILE)
    for name in new_entity_names:
        stub_path = entity_stub.entity_stub_path(name)
        if stub_path.exists():
            paths_to_commit.append(stub_path)

    summary_text = "; ".join(summaries) if summaries else \
        f"{len(changed_paths)} note(s) updated"
    message = f"auto: maintenance — {summary_text}{losses}"
    commit(paths_to_commit, message)
    print(message)
    return 0

