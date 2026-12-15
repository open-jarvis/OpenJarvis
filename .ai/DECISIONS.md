# OpenJarvis Decisions

## Workspace

- Use `/home/doron/OpenJarvis` as the only project workspace for this task.
- Do not create project agents under `/home/doron/.github/agents/`.

## Agent format

- Store workspace agents in `.github/agents/*.agent.md`.
- Set `target: github-copilot` for Copilot-specific interpretation.
- Set `name`, `description`, `tools`, `user-invocable: true`, and `disable-model-invocation: false`.
- Use only exact provider-qualified Copilot model IDs returned by the available model inventory.
- For Copilot Agent Host handoffs, use body instructions calling `request_agent_handoff`
  rather than unsupported `handoffs` frontmatter.
- Enable handoffs only through the workspace setting
  `chat.agentHost.handoffs.enabled`; do not modify global VS Code settings.
- Use native Copilot subagent `task`/`agent` delegation for parallel independent
  read-only work.
- Do not add the Local-only `agents` frontmatter allowlist to Copilot agents.

## Existing instructions

- Preserve `.github/instructions/learnings.instructions.md`.
- Do not create or overwrite `.github/copilot-instructions.md` when it is absent.

## Execution boundaries

- No application source changes.
- No credentials or secrets.
- No database, API, service, integration, or runtime changes.
- No commit or push.
- No global VS Code settings change.
- No service restart.
