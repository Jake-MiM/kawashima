"""Extract durable notes from conversation transcripts into the vault.

Reads transcripts from conversations/ (a Claude data export's conversations.json,
and/or individual Claude Code session transcripts dropped by the SessionEnd
hook as *.jsonl), sends each new
conversation to the model with the system prompt from prompts/extract.md,
and writes whatever notes it returns to notes/ — after validating each one
with validate.validate_note_content() so nothing malformed ever reaches the
pre-commit hook.

Cost controls (see MIN_TURNS / LONG_CONVERSATION_TURNS / MAX_CHUNKS_SAMPLED
below): a conversation under MIN_TURNS turns is skipped before any call —
too short to have yielded a note, not worth paying for the system prompt
and entity list. A conversation over LONG_CONVERSATION_TURNS turns has its
chunks sampled down to at most MAX_CHUNKS_SAMPLED (first, last, and
evenly-spaced middle chunks) rather than processed exhaustively.

API cost (see api_batch.py): requests go out as one Message Batch at half
price unless --live is given, and the part of every request that is the
same on each call — system prompt, entities.md, the existing note ids —
comes first and is marked for prompt caching. The note id list is frozen
at the start of the run so that prefix never changes mid-run; in --live
mode, ids written earlier in the same run follow it, after the cache mark.
An interrupted batch run leaves pending-extract.json behind and
the next run collects that batch rather than paying for a new one.

See `kawashima extract --help` for options.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import api_batch, validate
from .paths import (ENTITIES_FILE, CONVERSATIONS_DIR, NOTES_DIR, STATE_DIR, STATE_FILE,
                    VAULT, prompt_file)
from .validate import load_entities, validate_note_content

try:
    import anthropic
except ImportError:
    anthropic = None

EXTRACT_PROMPT_FILE = prompt_file("extract.md")

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-opus-5")
MAX_TOKENS = 8192
# Well under the model's 1M context — chunking only kicks in for genuinely
# long conversations, not as the common case.
MAX_CHARS_PER_CHUNK = 200_000
REQUEST_INTERVAL_SECONDS = 1.0   # --live only
PENDING_FILE = STATE_DIR / "pending-extract.json"
# Prompt-cache lifetime for the shared prefix. Live calls run back to back,
# so the default 5 minutes (refreshed on every hit) is enough. Batch
# requests run concurrently over up to an hour, so the docs recommend 1h
# there. A 1h write costs 2x input against 1.25x for 5m, so it only pays
# off above roughly a 50% hit rate (5m: ~20%) — the run summary prints the
# actual rate; KAWASHIMA_BATCH_CACHE_TTL=5m switches it.
LIVE_CACHE_TTL = "5m"
BATCH_CACHE_TTL = os.environ.get("KAWASHIMA_BATCH_CACHE_TTL", "1h")

# Cost controls — neither changes what a processed chunk sees, only which
# conversations/chunks are worth a call in the first place.
MIN_TURNS = 5             # below this, a conversation is too short to have
                           # yielded a note; skip it without paying for the
                           # system prompt + entity list on a call.
LONG_CONVERSATION_TURNS = 200   # trigger for chunk sampling, below.
MAX_CHUNKS_SAMPLED = 6           # cap on chunks sent for a long conversation:
                                  # first + last + evenly-spaced middle.

# What to process is decided by conversation id, not date: an export can turn up
# a conversation older than ones already done, and a date cut-off would skip it
# for good. A conversation whose call fails is retried on later runs, then left
# alone after this many attempts: some failures reproduce (the model declining,
# a transcript it echoes back instead of answering) and each retry is paid for.
# Set its "attempts" to 0 in state.json to try it again.
MAX_FAILED_ATTEMPTS = 3


@dataclass
class Conversation:
    id: str                # internal id for state tracking, not a note id
    date: str               # ISO YYYY-MM-DD, the conversation's own date
    turns: list              # list[(role, text)]
    source_label: str        # "conversations.json" | "claude-code-transcripts"
    source_type: str         # note frontmatter `source`: claude-chat | claude-code


# ---------------------------------------------------------------------------
# Normalising conversations — both formats reduce to Conversation objects.
# ---------------------------------------------------------------------------

def _extract_text_blocks(content):
    """content may be a plain string or a list of Claude content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(p for p in parts if p)
    return ""


def _parse_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def _file_date(path):
    return datetime.fromtimestamp(
        path.stat().st_mtime, tz=timezone.utc
    ).date().isoformat()


def normalize_export(path):
    """conversations.json — a Claude data export: an array of conversations,
    each with a chat_messages list of {sender, text} turns."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"warning: {path}: invalid JSON, skipping ({e})", file=sys.stderr)
        return []

    if isinstance(data, dict):
        data = data.get("conversations", [])
    if not isinstance(data, list):
        print(f"warning: {path}: expected an array of conversations, skipping",
              file=sys.stderr)
        return []

    conversations = []
    for i, conv in enumerate(data):
        if not isinstance(conv, dict):
            continue
        conv_id = conv.get("uuid") or f"export-{i}"
        messages = conv.get("chat_messages") or []

        turns = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("sender") or msg.get("role") or "unknown"
            text = msg.get("text") or _extract_text_blocks(msg.get("content"))
            text = (text or "").strip()
            if text:
                turns.append((role, text))
        if not turns:
            continue

        date = _parse_date(conv.get("created_at"))
        if date is None and messages and isinstance(messages[0], dict):
            date = _parse_date(messages[0].get("created_at"))
        if date is None:
            date = _file_date(path)
            print(f"warning: conversation {conv_id} has no parseable date, "
                  f"using file date {date}", file=sys.stderr)

        conversations.append(Conversation(
            id=f"chat-{conv_id}",
            date=date,
            turns=turns,
            source_label="conversations.json",
            source_type="claude-chat",
        ))
    return conversations


def normalize_session_transcript(path):
    """An individual Claude Code session transcript: one JSON object per
    line, each with a "message": {"role", "content"} for user/assistant
    turns. Tool use/result and thinking blocks are excluded — durable facts
    live in what was said, not in tool payloads."""
    turns = []
    first_ts = None
    with path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                print(f"warning: {path}:{lineno}: invalid JSON line, skipping",
                      file=sys.stderr)
                continue
            if not isinstance(entry, dict):
                continue
            if first_ts is None:
                first_ts = entry.get("timestamp")

            msg = entry.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role") or entry.get("type")
            if role not in ("user", "assistant"):
                continue
            text = _extract_text_blocks(msg.get("content"))
            text = (text or "").strip()
            if text:
                turns.append((role, text))

    if not turns:
        return None

    date = _parse_date(first_ts) or _file_date(path)
    return Conversation(
        id=f"cc-{path.stem}",
        date=date,
        turns=turns,
        source_label="claude-code-transcripts",
        source_type="claude-code",
    )


def load_conversations(folder):
    conversations = []
    if not folder.exists():
        return conversations

    export_path = folder / "conversations.json"
    if export_path.exists():
        conversations.extend(normalize_export(export_path))

    for path in sorted(folder.glob("*.jsonl")):
        conv = normalize_session_transcript(path)
        if conv is not None:
            conversations.append(conv)

    return conversations


# ---------------------------------------------------------------------------
# Chunking — split on message boundaries, never mid-message.
# ---------------------------------------------------------------------------

def render_transcript(turns):
    return "\n\n".join(f"### {role}\n{text}" for role, text in turns)


# Opaque encoded blobs — share codes, data URIs, embedded images,
# minified bundles — carry no extractable knowledge, inflate the chunk count,
# and when one dominates a chunk it pushes the instruction far enough out of
# view that the model echoes the transcript back instead of answering.
BLOB_MIN_CHARS = 500
_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{%d,}" % BLOB_MIN_CHARS)


def redact_blobs(turns):
    """Replace long runs of encoded data with a short placeholder."""
    out = []
    for role, text in turns:
        out.append((role, _BLOB_RE.sub(
            lambda m: f"[omitted: {len(m.group(0))} chars of encoded data]",
            text,
        )))
    return out


def chunk_turns(turns, max_chars):
    chunks = []
    current = []
    current_len = 0
    for turn in turns:
        turn_len = len(turn[0]) + len(turn[1]) + 8
        if current and current_len + turn_len > max_chars:
            chunks.append(current)
            current = []
            current_len = 0
        current.append(turn)
        current_len += turn_len
    if current:
        chunks.append(current)
    return chunks or [[]]


def sample_chunks(chunks, max_chunks):
    """First chunk, last chunk, plus evenly-spaced picks from the middle,
    capped at max_chunks total. A no-op if there are already few enough."""
    n = len(chunks)
    if n <= max_chunks:
        return chunks
    if max_chunks <= 1:
        return chunks[:1]
    indices = sorted({
        round(i * (n - 1) / (max_chunks - 1)) for i in range(max_chunks)
    })
    return [chunks[i] for i in indices]


# ---------------------------------------------------------------------------
# The API call.
# ---------------------------------------------------------------------------

def build_shared_content(entities_text, existing_ids):
    """The part of every request that is identical on every call in a run.
    It goes first, straight after the system prompt, and carries the cache
    mark — anything that varies per call (date, transcript) comes after."""
    ids_block = "\n".join(sorted(existing_ids)) if existing_ids else "(none yet)"
    return (
        f"## entities.md\n\n{entities_text}\n\n"
        f"## Existing note ids\n\n{ids_block}\n"
    )


def build_request(system_prompt, shared_text, date, transcript_text, cache_ttl,
                  written_ids=()):
    """Messages API params for one chunk. written_ids (--live only): ids
    written earlier in this run, after the frozen id list in shared_text."""
    tail = f"## Conversation date\n\n{date}\n\n"
    if written_ids:
        tail += ("## Note ids written earlier in this run\n\n"
                 + "\n".join(sorted(written_ids)) + "\n\n")
    tail += f"## Transcript\n\n{transcript_text}\n"
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": [{"type": "text", "text": system_prompt}],
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": shared_text,
             "cache_control": api_batch.cache_control(cache_ttl)},
            {"type": "text", "text": tail},
        ]}],
    }


class ExtractError(Exception):
    pass


def parse_notes_response(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ExtractError(
            f"model response was not valid JSON: {e}\n--- raw response ---\n{text}"
        )
    if not isinstance(data, list):
        raise ExtractError(
            f"model response JSON was not an array (got {type(data).__name__})"
        )
    return data


# ---------------------------------------------------------------------------
# Note rendering / writing.
# ---------------------------------------------------------------------------

def render_note(record, body):
    frontmatter = yaml.safe_dump(
        record, sort_keys=False, allow_unicode=True, default_flow_style=False,
    )
    return f"---\n{frontmatter}---\n\n{body.strip(chr(10))}\n"


def apply_supersession(target_id, new_id, today_str, entity_set, dry_run):
    path = NOTES_DIR / f"{target_id}.md"
    if not path.exists():
        print(f"warning: supersession target notes/{target_id}.md not found "
              f"(from {new_id}), skipping", file=sys.stderr)
        return False

    text = path.read_text(encoding="utf-8")
    m = validate.FRONTMATTER_RE.match(text)
    if not m:
        print(f"warning: notes/{target_id}.md has malformed frontmatter, "
              "cannot apply supersession", file=sys.stderr)
        return False
    fm_text, body = m.groups()
    data = yaml.safe_load(fm_text)
    if not isinstance(data, dict):
        print(f"warning: notes/{target_id}.md frontmatter did not parse, "
              "cannot apply supersession", file=sys.stderr)
        return False

    data["superseded_by"] = new_id
    data["updated"] = today_str
    ordered = {field: data.get(field) for field in validate.REQUIRED_FIELDS}
    new_text = render_note(ordered, body)

    errors = validate_note_content(new_text, target_id, entity_set)
    if errors:
        print(f"warning: applying supersession to notes/{target_id}.md would "
              "fail validation, skipping:", file=sys.stderr)
        for err in errors:
            print(f"  {err}", file=sys.stderr)
        return False

    if dry_run:
        print(f"[dry-run] would set notes/{target_id}.md superseded_by: {new_id}")
    else:
        path.write_text(new_text, encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# state.json
# ---------------------------------------------------------------------------

def load_state():
    if not STATE_FILE.exists():
        return {"last_run": None, "processed": {}}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        sys.exit(f"state.json is corrupt JSON: {STATE_FILE}")


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def record_failures(state, failed_convs, today_str):
    """Count a failed attempt for each (Conversation, error) in failed_convs."""
    if not failed_convs:
        return
    failed = state.setdefault("failed", {})
    for conv, error in failed_convs:
        entry = failed.setdefault(conv.id, {"date": conv.date, "attempts": 0})
        entry["attempts"] += 1
        entry["last_attempt"] = today_str
        entry["error"] = error[:300]
        if entry["attempts"] >= MAX_FAILED_ATTEMPTS:
            print(f"giving up on {conv.id} ({conv.date}) after "
                  f"{entry['attempts']} failed attempts — set its attempts to 0 "
                  "under 'failed' in state.json to try again", file=sys.stderr)


def load_existing_note_ids():
    if not NOTES_DIR.exists():
        return set()
    return {path.stem for path in NOTES_DIR.glob("*.md")}


# ---------------------------------------------------------------------------
# git commit
# ---------------------------------------------------------------------------

def describe_sources(conversations):
    counts = {}
    for c in conversations:
        counts[c.source_label] = counts.get(c.source_label, 0) + 1
    parts = []
    for label, count in counts.items():
        if label == "conversations.json":
            parts.append("conversations.json")
        else:
            parts.append(f"{count} session transcript{'s' if count != 1 else ''}")
    return " + ".join(parts) if parts else "conversations"


def commit(paths, message):
    rel_paths = [str(p.relative_to(VAULT)) for p in paths]
    subprocess.run(["git", "add", *rel_paths], cwd=VAULT, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=VAULT, check=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="kawashima extract",
        description="Extract durable notes from conversations/ transcripts into notes/."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Call the model and print proposed notes to stdout; write nothing "
             "to disk, state.json, or git.",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Process only the first N eligible conversations (oldest first).",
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
    if not EXTRACT_PROMPT_FILE.exists():
        sys.exit(f"missing prompt file: {EXTRACT_PROMPT_FILE}")

    system_prompt = EXTRACT_PROMPT_FILE.read_text(encoding="utf-8")
    entities_text = ENTITIES_FILE.read_text(encoding="utf-8")
    entity_set = load_entities()

    state = load_state()
    last_run = state.get("last_run")
    processed_ids = set(state.get("processed", {}).keys())
    attempts = {cid: f.get("attempts", 0)
                for cid, f in state.get("failed", {}).items()}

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

    conversations = load_conversations(CONVERSATIONS_DIR)
    if not conversations:
        print("conversations/ has no conversations to process.")
        return 0

    if pending:
        # Resume: the batch was built from these conversations; --limit and
        # the usual not-yet-processed filter don't apply.
        by_id = {c.id: c for c in conversations}
        candidates = [by_id[cid] for cid in pending["conversations"] if cid in by_id]
        missing = len(pending["conversations"]) - len(candidates)
        print(f"resuming message batch {pending['batch_id']} (submitted "
              f"{pending['submitted_at']}): {len(candidates)} conversation(s)"
              + (f", {missing} no longer in conversations/" if missing else ""))
    else:
        candidates = [
            c for c in conversations
            if c.id not in processed_ids
            and attempts.get(c.id, 0) < MAX_FAILED_ATTEMPTS
        ]
        candidates.sort(key=lambda c: c.date)
        if args.limit is not None:
            candidates = candidates[:args.limit]
        retrying = sum(1 for c in candidates if c.id in attempts)
        if retrying:
            print(f"retrying {retrying} conversation(s) that failed on an "
                  "earlier run")

    if not candidates:
        api_batch.clear_pending(PENDING_FILE)
        print("No new conversations since the last run.")
        return 0

    existing_ids = load_existing_note_ids()
    client = anthropic.Anthropic()
    today_str = datetime.now(timezone.utc).date().isoformat()
    use_batch = not args.live
    usage = api_batch.UsageTotals()

    written = []              # list[(note_id, text)]
    supersessions = []        # list[(target_id, new_id)]
    succeeded = []             # Conversation objects fully processed this run
    failed_convs = []          # list[(Conversation, last error)] — retried later
    max_processed_date = last_run

    # Plan every call up front — a batch is sent in one go.
    plan = []                 # list[(Conversation, chunks)]
    for conv in candidates:
        if len(conv.turns) < MIN_TURNS:
            print(f"=== {conv.id} ({conv.date}, {len(conv.turns)} turns) ===")
            print(f"  skip: {len(conv.turns)} turn(s), below the "
                  f"{MIN_TURNS}-turn floor — no API call")
            succeeded.append(conv)
            max_processed_date = (
                conv.date if max_processed_date is None
                else max(max_processed_date, conv.date)
            )
            continue

        chunks = chunk_turns(redact_blobs(conv.turns), MAX_CHARS_PER_CHUNK)
        if len(conv.turns) > LONG_CONVERSATION_TURNS:
            sampled = sample_chunks(chunks, MAX_CHUNKS_SAMPLED)
            if len(sampled) < len(chunks):
                print(f"  {conv.id}: {len(conv.turns)} turns: sampling "
                      f"{len(sampled)}/{len(chunks)} chunks (first, last, "
                      "evenly-spaced middle)")
            chunks = sampled
        plan.append((conv, chunks))

    # Frozen for the whole run, so the cached prefix is byte-identical on
    # every call.
    shared_text = build_shared_content(entities_text, existing_ids)

    batch_results = {}        # (conversation id, chunk index) -> batch result
    if use_batch and plan:
        if pending is None:
            requests, index = [], []
            for conv, chunks in plan:
                for i, chunk in enumerate(chunks):
                    custom_id = f"r{len(requests) + 1:05d}"
                    requests.append({"custom_id": custom_id, "params": build_request(
                        system_prompt, shared_text, conv.date,
                        render_transcript(chunk), BATCH_CACHE_TTL)})
                    index.append({"custom_id": custom_id, "conv": conv.id,
                                  "chunk": i})
            try:
                pending = api_batch.submit_batch(
                    client, anthropic, requests, PENDING_FILE,
                    {"dry_run": args.dry_run, "model": MODEL,
                     "conversations": [c.id for c in candidates],
                     "requests": index})
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                     anthropic.NotFoundError) as e:
                sys.exit(f"fatal: Claude API rejected the batch "
                          f"({type(e).__name__}): {e}. Check ANTHROPIC_API_KEY "
                          f"/ model access, then retry.")
        raw = api_batch.wait_for_batch(client, anthropic, pending["batch_id"])
        for entry in pending["requests"]:
            batch_results[(entry["conv"], entry["chunk"])] = raw.get(entry["custom_id"])

    for conv, chunks in plan:
        print(f"=== {conv.id} ({conv.date}, {len(conv.turns)} turns) ===")
        conv_items = []
        conv_failed = False
        conv_error = ""

        for i, chunk in enumerate(chunks):
            try:
                if use_batch:
                    message = api_batch.result_message(
                        batch_results.get((conv.id, i)))
                else:
                    message = api_batch.create_message(client, anthropic, build_request(
                        system_prompt, shared_text, conv.date,
                        render_transcript(chunk), LIVE_CACHE_TTL,
                        written_ids=[note_id for note_id, _ in written]))
                    time.sleep(REQUEST_INTERVAL_SECONDS)
                usage.add(message.usage)
                print(f"  chunk {i + 1}/{len(chunks)} "
                      f"{api_batch.usage_line(message.usage)}")
                items = parse_notes_response(api_batch.message_text(message))
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                     anthropic.NotFoundError) as e:
                sys.exit(f"fatal: Claude API rejected the request "
                          f"({type(e).__name__}): {e}. Check ANTHROPIC_API_KEY "
                          f"/ model access, then retry.")
            except Exception as e:
                print(f"warning: {conv.id} chunk {i + 1}/{len(chunks)}: {e}",
                      file=sys.stderr)
                conv_failed = True
                conv_error = f"chunk {i + 1}/{len(chunks)}: {e}"
                continue
            conv_items.extend(items)

        # Dedup across chunks of the same conversation, keep first occurrence.
        seen = set()
        deduped = []
        for item in conv_items:
            item_id = item.get("id") if isinstance(item, dict) else None
            if not item_id or item_id in seen:
                continue
            seen.add(item_id)
            deduped.append(item)

        for item in deduped:
            note_id = item.get("id")
            if not isinstance(note_id, str) or not note_id:
                print(f"warning: {conv.id}: note with no usable id, skipping: "
                      f"{item!r}", file=sys.stderr)
                continue
            if note_id in existing_ids:
                print(f"skip: {note_id} already exists")
                continue

            raw_entities = item.get("entities")
            entities_field = (
                [validate.to_wikilink(e) for e in raw_entities]
                if isinstance(raw_entities, list) else raw_entities
            )
            record = {
                "id": note_id,
                "type": item.get("type"),
                "entities": entities_field,
                "tags": item.get("tags"),
                "created": conv.date,
                "updated": today_str,
                "source": conv.source_type,
                "confidence": item.get("confidence"),
                "superseded_by": None,
            }
            body = item.get("body", "") or ""
            text = render_note(record, body)

            errors = validate_note_content(text, note_id, entity_set)
            if errors:
                label = "reject" if not args.dry_run else "[dry-run] REJECT"
                print(f"{label}: notes/{note_id}.md fails validation:")
                for err in errors:
                    print(f"  {err}")
                if args.dry_run:
                    print(text.rstrip("\n"))
                    print()
                continue

            existing_ids.add(note_id)
            written.append((note_id, text))
            if args.dry_run:
                print(f"[dry-run] ACCEPT: notes/{note_id}.md")
                print(text.rstrip("\n"))
                print()

            supersedes = item.get("supersedes")
            if supersedes:
                supersessions.append((supersedes, note_id))

        if conv_failed:
            print(f"  {conv.id}: one or more chunks failed, will retry next run",
                  file=sys.stderr)
            failed_convs.append((conv, conv_error))
        else:
            succeeded.append(conv)
            max_processed_date = (
                conv.date if max_processed_date is None
                else max(max_processed_date, conv.date)
            )

    for target_id, new_id in supersessions:
        apply_supersession(target_id, new_id, today_str, entity_set, args.dry_run)

    if usage.requests:
        print(usage.summary(MODEL, use_batch))

    if args.dry_run:
        api_batch.clear_pending(PENDING_FILE)
        print(f"dry-run: {len(written)} note(s) would be written from "
              f"{len(succeeded)}/{len(candidates)} conversation(s) "
              f"({len(supersessions)} supersession(s)).")
        return 0

    if not written and not succeeded:
        # Failed batch requests aren't billed; the next run sends them again.
        api_batch.clear_pending(PENDING_FILE)
        if failed_convs:
            record_failures(state, failed_convs, today_str)
            save_state(state)
            print("No conversations completed successfully; the failures are "
                  "recorded in state.json and retried next run.")
        else:
            print("No conversations completed successfully; state.json unchanged.")
        return 0

    NOTES_DIR.mkdir(exist_ok=True)
    changed_paths = []
    for note_id, text in written:
        path = NOTES_DIR / f"{note_id}.md"
        path.write_text(text, encoding="utf-8")
        changed_paths.append(path)
    for target_id, _ in supersessions:
        p = NOTES_DIR / f"{target_id}.md"
        if p.exists():
            changed_paths.append(p)

    state["last_run"] = max_processed_date
    state.setdefault("processed", {})
    for conv in succeeded:
        state["processed"][conv.id] = today_str
        state.get("failed", {}).pop(conv.id, None)
    record_failures(state, failed_convs, today_str)
    if "failed" in state and not state["failed"]:
        del state["failed"]
    save_state(state)
    # The batch's results are now reflected in notes/ and state.json.
    api_batch.clear_pending(PENDING_FILE)

    if changed_paths:
        message = f"auto: {len(written)} notes from {describe_sources(succeeded)}"
        commit(changed_paths, message)
        print(message)
    else:
        print(f"{len(succeeded)} conversation(s) processed, no notes produced.")

    return 0

