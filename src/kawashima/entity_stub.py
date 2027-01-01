"""entities/<name>.md hub pages.

Each entity in entities.md gets a stub page here: title, its one-line
description, and a Dataview query listing every note that references it.
These exist so Obsidian's graph view and backlinks work on the `[[name]]`
wikilinks used in note frontmatter (see AGENTS.md) — the entity name itself
needs to resolve to a real page for either to have something to point at.

Used by `init` and by `maintain`, which creates a stub the moment it adds
a new entity, so the link never dangles.

A stub is never overwritten once it exists — a hand-edited description on an
entity page is not maintenance's or migration's to clobber.
"""
import re

from .paths import ENTITY_DIR

ENTITY_LINE_RE = re.compile(r"^- `([a-z0-9][a-z0-9-]*)` — (.+)$")

STUB_TEMPLATE = """# {name}

{description}

```dataview
TABLE WITHOUT ID file.link AS note, type, created
FROM "notes"
WHERE contains(entities, this.file.link) AND superseded_by = null
SORT created DESC
```
"""


def parse_entity_descriptions(entities_text):
    """dict: entity name -> one-line description, from entities.md's
    '- `name` — description' bullet lines (section headers and the
    AUTO-ADDED marker are not bullets and are skipped)."""
    out = {}
    for line in entities_text.splitlines():
        m = ENTITY_LINE_RE.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def render_entity_stub(name, description):
    return STUB_TEMPLATE.format(name=name, description=description.strip())


def entity_stub_path(name):
    return ENTITY_DIR / f"{name}.md"


def write_entity_stub(name, description, dry_run=False):
    """Create entities/<name>.md if it doesn't already exist. Returns True
    if a stub was (or, under --dry-run, would be) created."""
    path = entity_stub_path(name)
    if path.exists():
        return False
    if not dry_run:
        ENTITY_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(render_entity_stub(name, description), encoding="utf-8")
    return True
