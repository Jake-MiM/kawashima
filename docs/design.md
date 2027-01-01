# Architecture and design notes

The reasoning behind kawashima. Most of it comes from failure modes seen on a real vault
of about 600 notes.

## The model proposes, deterministic code disposes

`maintain` asks the LLM for structured output: a JSON list of edit operations. The model
has no write access. Each operation is type-checked, then each resulting note is
validated against the schema before anything reaches disk.

An early version only did the second check. In one run the model returned the string
`"added [[backups]]"` where a list was expected. Python iterated over it character by
character, the note failed validation, and every other edit to that note was discarded
with it: 21 notes in a single run. The commit message still repeated the model's own claim
that the links had been added. Three changes followed:

- **Additive operations.** Linking an entity is its own operation (`entity_refs`). The
  model names an entity and some notes, and never restates existing state.
- **Per-operation isolation.** A malformed edit is dropped alone.
- **Reported, not assumed.** The commit message counts what didn't land, rather than
  trusting the model's summary of its own work.

Fields the model shouldn't control, such as `created`, `updated` and `confidence`, are set
or locked in code. Asked to supply a date, it guessed tomorrow's.

## Atomic merges

A merge writes two notes' facts into a survivor and marks the other as superseded. If the
survivor then fails validation, the absorbed note would be hidden behind one that never
received its content, which is silent data loss. Rejections are now resolved before any
write, and the affected merges are rolled back.

## Relatedness-aware batching

Output tokens, not the context window, are the binding constraint. A response has to fit
within `max_tokens` alongside the model's thinking, so a large vault must be partitioned,
and likely duplicates must land in the same partition.

The first version used union-find over shared entities. That produces chaining: A and B
share `docker`, B and C share `network`, and eventually 590 of 597 notes formed a single
cluster.

A stop-list of common entities would need manual upkeep. Instead, each pair is scored by
cosine similarity over entity and title-token features, weighted by inverse document
frequency. Clusters are then built greedily from the strongest pairs, under a size cap.
IDF is recomputed on every run, so it adapts to the vault.

Recall on 50 note pairs already known to be related:

| Method | Pairs co-located |
|---|---|
| Rarest entity per note | 37 |
| Capped union, rarest entity first | 40 |
| IDF-weighted entities and title tokens | 48 |
| The same, plus body tokens | 47 |

All used batches of at most 106 notes. The shipped version also caps clusters by length,
and scores 46 with existing supersession links hidden from it. With links visible it
co-locates all 50, because linked notes are joined first. This is one vault and a small
sample, so treat it as indicative.

## Failing closed

These jobs run headlessly, so silence has to mean success. A truncated or unparseable
response aborts the run with a non-zero exit and commits nothing, because "no changes
needed" and "the output was cut off" would otherwise be indistinguishable. The pre-commit
hook refuses the commit if the secret scanner is missing, rather than skipping the scan.

## Idempotency and spend

- **Resumable batches.** The batch id is persisted as soon as it exists, so an interrupted
  run collects its results instead of paying for inference twice.
- **Tracked by id, not by date.** An earlier version also used a date watermark, which
  permanently skipped older conversations that arrived late.
- **Bounded retries.** A conversation that keeps failing is dropped after three attempts.
- **Prompt caching.** `extract` puts the static prefix (system prompt, entities, existing
  note ids) first and marks it cacheable.

## Out of scope

- **Embeddings and vector search.** Agentic grep over a few hundred short notes works, with
  no index to drift out of sync.
- **A review queue for scheduled jobs.** Git is the rollback mechanism. A queue nobody
  reads is worse than a revertible commit.
- **Preferences and tone.** They belong in the harness's own instructions. Mixing them in
  makes it harder to treat a note as ground truth.
