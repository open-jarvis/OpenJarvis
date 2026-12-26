# Integration notes

Target: \`open-jarvis/OpenJarvis\`

The upstream project supports external MCP stdio servers in \`config.toml\` under \`[tools.mcp]\`. This optional example is placed in \`examples/computer_use_mcp/\` and does not change OpenJarvis runtime dependencies, default configuration, or installer.

## Proposed upstream PR

**Title:** Add opt-in Windows Computer Use MCP example

- Add a local stdio MCP server for screenshots and bounded desktop interaction.
- Keep input disabled unless \`OPENJARVIS_COMPUTER_CONTROL=1\` is explicitly set.
- Restrict application launch to Notepad, Calculator, Paint, and Explorer.
- Allowlist keyboard shortcuts and individual navigation/editing keys.
- Document configuration, installation, and screenshot privacy considerations.
- Add unit tests that mock OS interactions and do not control the real desktop.

The upstream repository is read-only for the contributor account. Changes must be pushed to a fork and proposed with a pull request.
