"""Where everything lives. The vault is a git repo of its own, separate from
this package, so publishing or forking the tool can never publish your notes.

Resolved once, at import, from KAWASHIMA_VAULT (the CLI sets it from
--vault) or else the current directory.
"""
import os
from pathlib import Path

VAULT = Path(os.environ.get("KAWASHIMA_VAULT") or ".").expanduser().resolve()
NOTES_DIR = VAULT / "notes"
ENTITY_DIR = VAULT / "entities"
CONVERSATIONS_DIR = VAULT / "conversations"
ENTITIES_FILE = VAULT / "entities.md"

# Run state: what has been processed, and any batch still in flight.
STATE_DIR = VAULT / ".kawashima"
STATE_FILE = STATE_DIR / "state.json"

PACKAGE_DIR = Path(__file__).resolve().parent


def prompt_file(name):
    """prompts/<name> in the vault if you've made your own, else the built-in."""
    own = VAULT / "prompts" / name
    return own if own.exists() else PACKAGE_DIR / "prompts" / name
