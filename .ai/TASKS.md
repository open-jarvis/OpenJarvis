# OpenJarvis Tasks

## Completed

- [x] Identify the repository and intended workspace.
- [x] Verify the Git root and current branch.
- [x] Inspect existing `.github` guidance.
- [x] Preserve existing repository instructions and dirty work.
- [x] Create the four OpenJarvis workspace custom agents.
- [x] Create concise persistent project context files.
- [x] Inspect the Copilot model inventory and add exact verified model preferences.
- [x] Add the Project Manager `agent` tool alias for named native subagent delegation.
- [x] Add explicit Agent Host handoff instructions to all four agents.
- [x] Enable `chat.agentHost.handoffs.enabled` in workspace settings.
- [x] Directly verify named invocation of the Architect agent.
- [x] Directly verify named invocation of the Implementer agent.
- [x] Directly verify named invocation of the Reviewer agent.
- [x] Verify parallel direct Architect/Reviewer invocations.
- [x] Verify PM as a main chat can invoke named Architect.
- [x] Verify PM as a main chat completes an independent Reviewer task return.

## Pending manual or environment checks

- [ ] Confirm the agents appear in VS Code Agent Customizations.
- [ ] Reload or reopen the repository if the Agent Customizations dropdown is not refreshed.
- [x] Start a new Copilot chat and confirm live handoff-tool status: `request_agent_handoff` is absent.
- [ ] Test one representative handoff with explicit user confirmation.

## Unverified

- Runtime model-picker selection and fallback behavior.
- Live availability of `request_agent_handoff` in a usable Copilot chat.
- VS Code custom-agent discoverability.
