import importlib
import json
import subprocess
import sys
import types

import pytest

HUB = "home-server"


def git(vault, *args):
    return subprocess.run(["git", *args], cwd=vault, check=True,
                          capture_output=True, text=True).stdout


class Vault:
    """A throwaway vault, with the API replaced by canned replies."""

    def __init__(self, path, monkeypatch):
        self.path = path
        self.monkeypatch = monkeypatch
        self.requests = []

    def load(self, name):
        return importlib.import_module(f"kawashima.{name}")

    def note(self, note_id, entities=(HUB,), body="A fact.", superseded_by=None):
        text = self.load("maintain").render_note({
            "id": note_id, "type": "fact",
            "entities": [f"[[{e}]]" for e in entities], "tags": ["t"],
            "created": "2026-01-01", "updated": "2026-01-01",
            "source": "manual", "confidence": "high",
            "superseded_by": superseded_by}, body)
        (self.path / "notes" / f"{note_id}.md").write_text(text, encoding="utf-8")

    def read(self, note_id):
        text = (self.path / "notes" / f"{note_id}.md").read_text(encoding="utf-8")
        import yaml
        front, body = self.load("validate").FRONTMATTER_RE.match(text).groups()
        return yaml.safe_load(front), body.strip()

    def commit(self):
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "--no-verify", "-m", "setup")

    def last_message(self):
        return git(self.path, "log", "-1", "--format=%s").strip()

    def reply_with(self, *replies):
        """Each batch request gets the next reply: a dict/list, or raw text."""
        api = self.load("api_batch")
        replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]

        def submit(client, anthropic, requests, pending_path, extra):
            self.requests = requests
            return {**extra, "batch_id": "b", "submitted_at": "now"}

        def wait(client, anthropic, batch_id):
            return {r["custom_id"]: text for r, text in zip(self.requests, replies)}

        fake = types.SimpleNamespace(
            Anthropic=lambda: None,
            **{e: type(e, (Exception,), {}) for e in
               ("AuthenticationError", "PermissionDeniedError", "NotFoundError")})
        for module in ("extract", "maintain"):
            self.monkeypatch.setattr(self.load(module), "anthropic", fake)
        self.monkeypatch.setattr(api, "submit_batch", submit)
        self.monkeypatch.setattr(api, "wait_for_batch", wait)
        self.monkeypatch.setattr(api, "result_message", lambda text:
                                 types.SimpleNamespace(usage=None, text=text))
        self.monkeypatch.setattr(api, "message_text", lambda m: m.text)

    def maintain(self, *replies):
        self.commit()
        self.reply_with(*replies)
        return self.load("maintain").main([])


@pytest.fixture
def vault(tmp_path, monkeypatch):
    path = tmp_path / "vault"
    subprocess.run([sys.executable, "-m", "kawashima", "init", str(path),
                    "--no-secret-scan"], check=True, capture_output=True)
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    (path / ".kawashima").mkdir()
    monkeypatch.setenv("KAWASHIMA_VAULT", str(path))
    # Modules resolve the vault when imported, so each test needs fresh ones.
    for name in [m for m in sys.modules if m.startswith("kawashima")]:
        monkeypatch.delitem(sys.modules, name)
    return Vault(path, monkeypatch)
