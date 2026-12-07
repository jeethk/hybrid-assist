---
name: setup
description: Help the user set up or reconfigure Hybrid Assist - Ollama connection, hosted provider, workspace data policy, and model capability evidence. Use when the user asks to set up, configure, enable hosted escalation, or change the policy for a project.
---

# Hybrid Assist setup

Settings live in three places. Keep them apart:

| What | Where | How to change |
|---|---|---|
| Ollama URL, hosted provider, API key, default classification | Plugin options. The API key goes to secure storage. | `/plugin` → Installed → hybrid-assist → Configure options |
| Write checked drafts to new files (saves Claude re-typing them) | Plugin option `④ Files · Write new files` (off by default); a project can override with `allow_new_files = true/false` in its policy | `/plugin` → hybrid-assist → Configure options |
| Per-project data policy | `<project>/.hybrid-assist/policy.toml` | `hybrid-assist policy init` in the project, then edit |
| Advanced tuning, extra hosted providers, model capability overrides | `~/.config/hybrid-assist/config.toml` | edit the file (template: `config/config.example.toml` in the plugin) |

Steps:

1. Run `hybrid_status` to see the current state.
2. Local-only use needs only a reachable Ollama with at least one chat model. No API key is needed. On a machine that cannot run local models, set `① Local · Use local models` off: tasks then start at hosted tier 1.
3. Hosted escalation needs all of these:
   - plugin options `② ③ Hosted tiers · Enable` on, plus tier 1 base URL and key (tier 2 optional). Model id is optional: empty means every chat model the provider lists (right for gateways like FreeLLMAPI);
   - a workspace policy that allows it: `classification = "public"`, or `"internal"` with `allow_hosted_internal = true`.

   Without a policy file the workspace is `internal` and hosted use is blocked. That is deliberate.
4. Never ask the user to paste an API key into the chat. Tell them to enter it in the plugin options dialog.
5. Suggest running `hybrid-assist benchmark` once (several minutes). It records which local model is actually good at what, and the router uses that evidence. `hybrid_benchmark` with `include_hosted` also measures the top hosted models of each provider, paced for free-tier rate limits.
6. After changing plugin options, the user must restart Claude Code (or run `/mcp` → reconnect) for the MCP server to pick them up. After changing the plugin's code, `/reload-plugins` is not enough: use `/mcp` → hybrid-assist → Reconnect.
7. `hybrid-assist policy init` inside a project that sits in a bigger git repository needs `--here` (this folder) or `--git-root` (the whole repository). Use `--here` unless the user wants the policy for every project in the repository.
8. Gateways such as FreeLLMAPI: leave the model id empty or set `auto, gpt-oss-120b` (see the README's FreeLLMAPI section). Never suggest the gateway's own "connect Claude Code" step: it routes Claude itself through the gateway, replacing the user's Claude subscription as the orchestrator.
9. Hosted benchmarks need the plugin's key, which only the MCP server has: run `hybrid_benchmark` with `include_hosted` (and `include_local: false` if local models are already measured), not the terminal CLI.
