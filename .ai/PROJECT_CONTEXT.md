# OpenJarvis Project Context

## Verified repository facts

- Repository: `open-jarvis/OpenJarvis`
- Workspace root: `/home/doron/OpenJarvis`
- Git branch: `fix/telegram-response-reliability`
- Project instructions: `.github/instructions/learnings.instructions.md`
- Workspace custom-agent location: `.github/agents/*.agent.md`
- Active harness: VS Code Agent Host using GitHub Copilot

## Multi-agent configuration

The workspace defines four user-invocable custom agents:

- **Project Manager**: coordination and direct handling of simple approved work.
- **Architect**: read-only analysis and implementation planning.
- **Implementer**: approved, minimal implementation and targeted validation.
- **Reviewer**: read-only review of correctness, regressions, security, and tests.

## Verified model assignments

- Exact Copilot inventory IDs were found for candidate assignments:
  - Project Manager: Copilot Fusion, with Claude Haiku 5.5 fallback.
  - Architect: Claude Sonnet 5.5, with Claude Sonnet 5 and Claude Opus 5.5 fallbacks.
  - Implementer: MAI Code 2 Flash, with MAI Code 2 fallback.
  - Reviewer: Claude Haiku 5.5, with Claude Haiku 4.5 fallback.
- Agent Customizations model-selection and fallback behavior remain to be verified.

## Delegation mechanism

- Copilot native subagent delegation is the active mechanism.
- The Project Manager includes the `agent` tool alias for named specialist invocation.
- The `agents` frontmatter allowlist is not used because it is Local-harness-only.
- Parallel subagents are allowed only for independent read-only investigations.
- The workspace setting `chat.agentHost.handoffs.enabled` is enabled.
- A fresh Copilot chat reported `request_agent_handoff` absent from the live tool inventory,
  so Agent Host handoffs are not currently activated and must not be claimed as working.

## Protection constraints

- Do not change application source, integrations, credentials, databases, API behavior, or running services.
- Do not restart services, commit, or push unless separately requested.
- Preserve existing repository instructions and dirty working-tree changes.
- Keep configuration changes infrastructure-only and limited to the approved agent/context files.
