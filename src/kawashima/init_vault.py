"""Create a vault, or add whatever an existing one is missing. Never
overwrites a file that is already there."""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .paths import PACKAGE_DIR

TEMPLATE_DIR = PACKAGE_DIR / "template"
TEMPLATE_FILES = {          # template name -> name in the vault
    "AGENTS.md": "AGENTS.md",
    "CLAUDE.md": "CLAUDE.md",
    "entities.md": "entities.md",
    "Index.md": "Index.md",
    "gitignore": ".gitignore",
}


def git(vault, *args):
    return subprocess.run(["git", *args], cwd=vault, capture_output=True, text=True)


def install_hook(vault, secret_scan):
    hooks = Path(git(vault, "rev-parse", "--git-path", "hooks").stdout.strip())
    hook = (vault / hooks if not hooks.is_absolute() else hooks) / "pre-commit"
    if hook.exists():
        print(f"  kept      {hook} (already there — see docs/guardrails.md to combine them)")
        return
    text = (TEMPLATE_DIR / "pre-commit").read_text(encoding="utf-8")
    text = text.replace("@PYTHON@", shlex.quote(sys.executable))
    text = text.replace("@SECRET_SCAN@", "yes" if secret_scan else "no")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(text, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    print(f"  installed {hook}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kawashima init", description=__doc__)
    parser.add_argument("folder", nargs="?",
                        default=os.environ.get("KAWASHIMA_VAULT") or ".")
    parser.add_argument("--no-secret-scan", action="store_true",
                        help="don't require gitleaks before each commit")
    args = parser.parse_args(argv)

    vault = Path(args.folder).expanduser().resolve()
    vault.mkdir(parents=True, exist_ok=True)
    top = git(vault, "rev-parse", "--show-toplevel")
    if top.returncode == 0 and Path(top.stdout.strip()).resolve() != vault:
        sys.exit(f"{vault} is inside another git repo ({top.stdout.strip()}). A vault "
                 "needs a repo of its own, so your notes can't be committed to "
                 "someone else's.")

    print(f"vault: {vault}")
    for name in ("notes", "entities", "conversations"):
        (vault / name).mkdir(exist_ok=True)
    own_entities = (vault / "entities.md").exists()
    for source, name in TEMPLATE_FILES.items():
        if (vault / name).exists():
            print(f"  kept      {name}")
        else:
            shutil.copyfile(TEMPLATE_DIR / source, vault / name)
            print(f"  created   {name}")
    if top.returncode != 0:
        result = git(vault, "init", "-q", "-b", "main")
        if result.returncode != 0:
            sys.exit(f"git init failed: {result.stderr.strip()}")
        print("  git init")
    install_hook(vault, not args.no_secret_scan)

    # Not on the first run: those entities are placeholders to be replaced, and
    # their pages would be left behind.
    if own_entities:
        os.environ["KAWASHIMA_VAULT"] = str(vault)
        sys.modules.pop("kawashima.paths", None)
        from . import entity_stub
        descriptions = entity_stub.parse_entity_descriptions(
            (vault / "entities.md").read_text(encoding="utf-8"))
        made = sum(entity_stub.write_entity_stub(name, description)
                   for name, description in descriptions.items())
        print(f"  entities  {len(descriptions)} listed, {made} new hub page(s)")

    if not args.no_secret_scan and not shutil.which("gitleaks"):
        print("\ngitleaks isn't installed, so commits will be refused until it is:\n"
              "  https://github.com/gitleaks/gitleaks#installing\n"
              "Or delete the hook and re-run init with --no-secret-scan.")
    if not own_entities:
        print("\nNext: replace the examples in entities.md with your own, then run "
              "`kawashima init` again\nto create their hub pages.")
    print("\nIf you push this vault anywhere, use a PRIVATE repo.")
    return 0
