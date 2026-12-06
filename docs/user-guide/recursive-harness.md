# Recursive harness (morning digest)

Harness²-style nightly improvement for the **morning digest harness** only: shadow probes over recent digest runs, blind selection on briefing text, then automatic adoption of an updated harness tree (prompts, skills, tools, memory — not application Python code).

Delivery stays off during probes: no TTS, no WhatsApp send, no live digest delivery.

## Enable

Add to `~/.openjarvis/config.toml`:

```toml
[learning.harness2]
enabled = true
schedule = "0 2 * * *"   # cron; default 2 AM
timezone = ""            # optional; falls back to [digest].timezone
mode = "parallel"
k = 1
```

Allow the night agent in the scheduler:

```toml
[scheduler]
allowed_agents = [..., "harness2_night"]
```

Or run `jarvis harness2 enable-schedule` to set `enabled`, allowlist `harness2_night`, and register the cron task.

State lives under `~/.openjarvis/learning/harness2/` (`trees/active`, audit log, experience library).

## CLI

| Command | Purpose |
|--------|---------|
| `jarvis harness2 run` | Run one full night now (probes + adopt) |
| `jarvis harness2 run --dry-night` | Run probes and selection **without** writing `trees/active` |
| `jarvis harness2 status` | Config, active tree fingerprint, lock, recent audit |
| `jarvis harness2 rollback` | Restore the previous adopted tree from audit snapshots |
| `jarvis harness2 enable-schedule` | Enable config + scheduler cron for `harness2_night` |

Start with `--dry-night` to confirm the cycle completes before enabling auto-adopt on a schedule.

## Morning digest

The live 07:00 digest mounts `learning/harness2/trees/active/` when valid; otherwise it uses the built-in persona and section prompts. Ops settings (TTS voice, connector credentials, WhatsApp allowlists) stay in `[digest]` and connectors — they are not part of the harness tree.

See [Morning Digest](morning-digest.md) for setup and delivery.

## Not Spec Search

**LLM-guided Spec Search** is a separate learning path: scored gates, benchmark-style evaluation, and typed config edits across agents. Harness² here is score-blind contrastive improvement on digest artifacts only. See [LLM-Guided Spec Search](llm-guided-spec-search.md).
