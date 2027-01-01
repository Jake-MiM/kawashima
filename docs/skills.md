# Agent skills

Three skills for the steps that need judgement. All are human-in-the-loop: the agent
proposes, and nothing changes until you approve it.

| Skill | Function | When to run |
|---|---|---|
| [`/session-memory`](../skills/session-memory/SKILL.md) | Distils the current context window into durable notes before it's lost | End of a session |
| [`/reality-test`](../skills/reality-test/SKILL.md) | Detects drift by grounding notes against the live environment, using read-only checks | Monthly, or before relying on old notes |
| [`/skill-training`](../skills/skill-training/SKILL.md) | Feeds lessons from the vault back into your other agent skills | After a batch of new notes |

```bash
cp -r skills/* ~/.claude/skills/     # Claude Code
cp -r skills/* ~/.agents/skills/     # Codex and other harnesses that share this folder
```

Create the folder first if it doesn't exist. Invoke a skill as a slash command in Claude
Code, or by asking for it, such as "save what we learned".
