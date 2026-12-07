# Source Baseline Assessment — Uploaded Hybrid Assist 0.2.0

## Inspected archive
`claude-pro-hybrid-assist.zip` (not in this repository; on 6 December 2026 it is at `C:\Users\user\Downloads\claude-pro-hybrid-assist.zip`). The 0.2.0 code was never committed to git and has been removed from the working tree; 2.0 is a fresh implementation.

Files inspected include:
- `README.md`
- `pyproject.toml`
- `.claude-plugin/plugin.json`
- `hooks/hooks.json`
- `src/hybrid_assist/settings.py`
- `src/hybrid_assist/stage_engine.py`
- `src/hybrid_assist/mcp_stdio.py`
- `src/hybrid_assist/hook_cli.py`
- `src/hybrid_assist/status.py`
- `scripts/setup_wizard.py`
- `skills/delegate/SKILL.md`
- `skills/setup/SKILL.md`
- `skills/status/SKILL.md`

## Source-derived observations
1. Plugin metadata declares version `0.2.0`, Python `>=3.9`, and no runtime dependencies.
2. The plugin manifest sets `auto_draft_on_every_prompt` to `true` by default and configures the MCP server plus prompt hook.
3. `hooks/hooks.json` registers a `UserPromptSubmit` command hook with a 120-second timeout.
4. The stage engine implements local Ollama and hosted API drafting stages. The existing architecture is a fixed staged pipeline, not a general capability-aware router.
5. The weak-output decision includes heuristic checks based on response length and phrases such as `cannot`, `unable`, `unknown` and `insufficient`.
6. The setup wizard writes `FREE_LLM_API_KEY` into `~/.config/hybrid-assist/.env` and applies file mode `0600`. This is plaintext file storage, even though access permissions are restricted.
7. The plugin manifest describes the API key as stored in a system secure credential store. That is correct for the plugin-options path: Claude Code stores `sensitive` options securely. Only the separate setup wizard wrote the key in plaintext. *(Corrected 6 Dec 2026: the first version of this note called the manifest claim wrong.)* Resolved in 2.0: the plugin option is the single key path.
8. The setup wizard requests a hosted API key even though hosted inference is described as optional in other parts of the configuration.
9. The default Ollama model in the manifest/setup is `qwen2.5-coder:7b`; this differs from the user's current model inventory and should not be assumed present.
10. The delegate skill instructs Claude to verify draft output before relying on it. This review principle should be preserved.
11. The MCP server is handwritten rather than built on a maintained MCP SDK.
12. The uploaded archive does not contain an automated test suite.

## Assessment boundaries
- These are static source observations from the uploaded archive.
- The source was not executed against live Ollama, hosted providers or Claude Code as part of this documentation task.
- The proposed 2.0 design is a recommendation, not functionality already present in the archive.

## Resolution in 2.0
Each observation is addressed in §3 of `HYBRID_ASSIST_2_0_ARCHITECTURE_AND_IMPLEMENTATION_PLAN.md` ("Lessons carried over from 0.2.0").
