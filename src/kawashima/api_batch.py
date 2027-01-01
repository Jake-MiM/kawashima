"""Shared Claude API plumbing for extract and maintain.

Two cost levers (see docs/design.md):

- Message Batches API — half price on input and output. By default both
  scripts send every request of a run as one Message Batch, wait for it to
  end (usually under an hour, at most 24 h), then process the results
  exactly as they would live responses. The batch id is written to a
  pending file the moment the batch exists, so a run that dies while
  waiting is picked up by the next run instead of paying for a second
  batch. `--live` on either script skips the batch and calls the API
  directly, as before.
- Prompt caching — extract marks the part of each request that is the
  same on every call (system prompt, entities.md, the note id list) with
  cache_control, so repeat reads of it are billed at the cache-read rate.
  Caching and batch discounts stack.

Every call's token usage is logged, and UsageTotals prints a run total
(including the cache hit rate) at the end.
"""
import json
import random
import sys
import time
from datetime import datetime, timezone

POLL_INTERVAL_SECONDS = 60
MAX_RETRIES = 5
RETRY_BASE_DELAY = 2.0
RETRY_MAX_DELAY = 60.0


class RequestFailed(Exception):
    """A batch request that did not succeed (errored / canceled / expired).
    Not billed by the API, so the caller can simply retry it next run."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cache_control(ttl):
    """A cache_control block. ttl is '5m' (the API default) or '1h'."""
    if ttl not in ("5m", "1h"):
        raise ValueError(f"cache ttl must be '5m' or '1h', got {ttl!r}")
    block = {"type": "ephemeral"}
    if ttl == "1h":
        block["ttl"] = "1h"
    return block


# ---------------------------------------------------------------------------
# Retries.
# ---------------------------------------------------------------------------

def with_retries(fn, anthropic_mod, retry_connection_errors=True):
    """Call fn(), retrying rate limits, 5xx and (optionally) connection
    errors with exponential backoff. Anything else is raised at once.

    retry_connection_errors=False is for batch creation: a connection error
    there may mean the batch was created and only the reply was lost, and a
    blind retry would pay for the whole batch twice."""
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            return fn()
        except anthropic_mod.RateLimitError as e:
            last_exc = e
        except anthropic_mod.APIStatusError as e:
            if e.status_code >= 500:
                last_exc = e
            else:
                raise
        except anthropic_mod.APIConnectionError as e:
            if not retry_connection_errors:
                raise
            last_exc = e

        delay = min(RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 1),
                     RETRY_MAX_DELAY)
        print(f"  retry {attempt + 1}/{MAX_RETRIES} after {delay:.1f}s: {last_exc}",
              file=sys.stderr)
        time.sleep(delay)
    raise last_exc


# ---------------------------------------------------------------------------
# Live calls.
# ---------------------------------------------------------------------------

def create_message(client, anthropic_mod, params):
    return with_retries(lambda: client.messages.create(**params), anthropic_mod)


def stream_message(client, anthropic_mod, params):
    """For large max_tokens, where a non-streaming call trips the SDK's own
    ~10 min guard (see maintain)."""
    def go():
        with client.messages.stream(**params) as stream:
            return stream.get_final_message()
    return with_retries(go, anthropic_mod)


def message_text(message):
    return "".join(block.text for block in message.content if block.type == "text")


# ---------------------------------------------------------------------------
# Message Batches.
# ---------------------------------------------------------------------------

def load_pending(path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        sys.exit(f"{path} is corrupt JSON — check the batch id in it by hand, "
                  "then delete it")


def save_pending(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def clear_pending(path):
    if path.exists():
        path.unlink()


def submit_batch(client, anthropic_mod, requests, pending_path, pending_extra):
    """Create a Message Batch and record it in pending_path straight away.
    requests: list of {"custom_id": str, "params": dict}. Returns the
    pending record (pending_extra plus batch_id and submitted_at)."""
    batch = with_retries(
        lambda: client.messages.batches.create(requests=requests),
        anthropic_mod, retry_connection_errors=False,
    )
    pending = dict(pending_extra)
    pending["batch_id"] = batch.id
    pending["submitted_at"] = _now()
    save_pending(pending_path, pending)
    print(f"submitted message batch {batch.id}: {len(requests)} request(s) "
          f"(recorded in {pending_path.name}; an interrupted run resumes it)",
          flush=True)
    return pending


def wait_for_batch(client, anthropic_mod, batch_id, poll_interval=None):
    """Poll until the batch has ended, then download every result.
    Returns {custom_id: result}; each result has .type in succeeded /
    errored / canceled / expired (see result_message())."""
    poll_interval = POLL_INTERVAL_SECONDS if poll_interval is None else poll_interval
    last_line = None
    while True:
        batch = with_retries(lambda: client.messages.batches.retrieve(batch_id),
                              anthropic_mod)
        c = batch.request_counts
        line = (f"{batch.processing_status}: {c.processing} processing, "
                f"{c.succeeded} succeeded, {c.errored} errored, "
                f"{c.expired} expired, {c.canceled} canceled")
        if line != last_line:
            print(f"  {_now()} batch {batch_id} {line}", flush=True)
            last_line = line
        if batch.processing_status == "ended":
            break
        time.sleep(poll_interval)

    results = with_retries(
        lambda: list(client.messages.batches.results(batch_id)), anthropic_mod)
    return {r.custom_id: r.result for r in results}


def result_message(result):
    """The Message of a succeeded batch result; RequestFailed otherwise."""
    if result is None:
        raise RequestFailed("no result for this request in the batch")
    if result.type == "succeeded":
        return result.message
    if result.type == "errored":
        err = getattr(result, "error", None)
        inner = getattr(err, "error", err)
        raise RequestFailed(f"batch request errored "
                            f"({getattr(inner, 'type', 'error')}): "
                            f"{getattr(inner, 'message', '')}")
    raise RequestFailed(f"batch request {result.type} (not billed)")


# ---------------------------------------------------------------------------
# Token usage.
# ---------------------------------------------------------------------------

def _tok(usage, field):
    return (getattr(usage, field, 0) or 0) if usage is not None else 0


def usage_line(usage):
    return (f"tokens: in {_tok(usage, 'input_tokens'):,} · "
            f"cache write {_tok(usage, 'cache_creation_input_tokens'):,} · "
            f"cache read {_tok(usage, 'cache_read_input_tokens'):,} · "
            f"out {_tok(usage, 'output_tokens'):,}")


class UsageTotals:
    def __init__(self):
        self.requests = 0
        self.input = 0
        self.cache_write = 0
        self.cache_read = 0
        self.output = 0

    def add(self, usage):
        if usage is None:
            return
        self.requests += 1
        self.input += _tok(usage, "input_tokens")
        self.cache_write += _tok(usage, "cache_creation_input_tokens")
        self.cache_read += _tok(usage, "cache_read_input_tokens")
        self.output += _tok(usage, "output_tokens")

    def summary(self, model, batched):
        mode = ("Message Batches (half price)" if batched else "live API")
        cached = self.cache_write + self.cache_read
        hit = (f" (hit rate {100 * self.cache_read / cached:.0f}%)"
               if cached else "")
        return (f"usage: {self.requests} request(s) to {model} via {mode} — "
                f"input {self.input:,} · cache write {self.cache_write:,} · "
                f"cache read {self.cache_read:,}{hit} · "
                f"output {self.output:,} tokens")
