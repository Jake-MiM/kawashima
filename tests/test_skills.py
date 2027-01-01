from pathlib import Path

import pytest
import yaml

SKILLS = sorted((Path(__file__).parent.parent / "skills").glob("*/SKILL.md"))


@pytest.mark.parametrize("path", SKILLS, ids=lambda p: p.parent.name)
def test_skill_frontmatter(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])
    assert data["name"] == path.parent.name
    assert 0 < len(data["description"]) <= 1024
