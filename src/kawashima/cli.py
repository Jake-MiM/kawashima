"""kawashima init | extract | maintain | validate | capture"""
import argparse
import os
import sys

from . import __version__

COMMANDS = {
    "init": "scaffold a vault, its entity pages and pre-commit guardrails",
    "extract": "LLM job: distil new transcripts into atomic notes",
    "maintain": "LLM job: supersede, merge, link and repair notes",
    "validate": "check notes against the schema",
    "capture": "Claude Code SessionEnd hook: ingest the session transcript",
}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="kawashima",
        description="A persistent memory layer for AI agents.",
        epilog="commands:\n" + "\n".join(f"  {c:<10}{h}" for c, h in COMMANDS.items())
               + "\n\n`kawashima <command> --help` lists a command's own options.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--vault", help="vault folder (default: $KAWASHIMA_VAULT, "
                                        "else the current folder)")
    parser.add_argument("command", choices=COMMANDS, metavar="command")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    # Runs are usually logged to a file, where Python would otherwise hold output
    # back and git's messages would appear ahead of ours.
    sys.stdout.reconfigure(line_buffering=True)

    if args.vault:
        os.environ["KAWASHIMA_VAULT"] = args.vault

    # Imported late: the modules resolve the vault's location on import.
    if args.command == "init":
        from .init_vault import main as run
    elif args.command == "capture":
        from .capture import main as run
    else:
        from .paths import ENTITIES_FILE, STATE_DIR, VAULT
        if not ENTITIES_FILE.exists():
            sys.exit(f"{VAULT} is not a vault (no entities.md). Create one with "
                     "`kawashima init <folder>`, or point --vault at yours.")
        STATE_DIR.mkdir(exist_ok=True)
        if args.command == "extract":
            from .extract import main as run
        elif args.command == "maintain":
            from .maintain import main as run
        else:
            from .validate import main as run
    return run(args.args)
