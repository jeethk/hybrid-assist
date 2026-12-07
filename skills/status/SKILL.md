---
name: status
description: Diagnose Hybrid Assist - check Ollama and hosted provider health, discovered models, capability evidence, workspace data policy and circuit breakers. Use when delegation fails, returns no_delegation, or the user asks whether Hybrid Assist is working.
---

# Hybrid Assist status

1. Call `hybrid_status` with `workspace` set to the current project directory.
2. Report briefly:
   - Ollama: reachable or not, and its version. If unreachable on WSL with Ollama running on Windows, suggest setting the plugin option `ollama_base_url` to the Windows host address.
   - Escalation order: `settings.escalation_order` (local -> hosted tier 1 -> tier 2 -> Claude).
   - Models: local ids, which are loaded, and benchmark evidence (or "not benchmarked"). Hosted: per provider from `hosted_models` (tier, model count, how many benchmarked), and `catalog_updated`. Do not list every hosted model id.
   - Hosted: enabled or disabled; for each provider, ready or the missing fields. Never print keys; the tool shows only `set` or `missing`. An empty model means "all listed models" and is fine.
   - `discovery_errors` / `discovery_notes`: e.g. a 401 from `/models` means the key is wrong; "using cached list" means the provider is currently unreachable.
   - Workspace: policy file path or "none", classification, and whether hosted use is possible here.
   - Open circuit breakers and config warnings, plus the top-level `warnings`:
     - `server.code_changed_since_start`: the running MCP server is older than the code on disk. Tell the user to run `/mcp` → hybrid-assist → Reconnect (`/reload-plugins` does not restart it).
     - `ANTHROPIC_BASE_URL` warning: Claude Code itself is routed through a gateway (e.g. FreeLLMAPI's "connect Claude Code"), so the orchestrator is not Claude. Point the user to the `env` block of the named `settings.json`.
3. Suggest the single most useful next step, for example:
   - `ollama pull <model>`
   - `/plugin` → hybrid-assist → Configure options
   - `hybrid-assist policy init` in the project
   - `hybrid-assist benchmark` to record verified capabilities
