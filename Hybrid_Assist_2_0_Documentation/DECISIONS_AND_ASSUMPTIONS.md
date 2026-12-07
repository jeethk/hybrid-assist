# Hybrid Assist 2.0 — Decisions and Assumptions

## Confirmed by the user
1. **Delegation:** Intelligent. Claude Code decides when to delegate; Hybrid Assist decides where.
2. **Hosted inference:** Automatic escalation. Once hosted inference is enabled and the workspace policy permits it, eligible requests may escalate without per-request approval.
3. **Execution permissions:** Proposal-only. Delegated models return code, patches, commands and plans as proposals; they never apply changes or run commands.

## Design constraints adopted
- Claude Code remains the primary orchestrator and final reviewer.
- Ollama is the local-first inference runtime.
- Hosted providers are optional and provider-neutral (OpenAI- or Anthropic-compatible).
- Hosted escalation is not blanket permission to send repository data.
- Restricted data is never sent to hosted providers.
- Secrets are redacted, and private keys are blocked, before any hosted request.
- Context is minimised: only the files Claude names, inside the workspace, never deny-listed files.
- No automatic shell execution, package installation, environment changes, destructive Git operations or infrastructure changes.
- One local model at a time on the RTX 3060 12 GB.
- No LangGraph, Redis, database or OpenTelemetry until a concrete requirement exists.

## Decisions made during implementation (6 December 2026)

| Decision | Choice | Why |
|---|---|---|
| Runtime dependencies | None (Python standard library) | A marketplace plugin has no install step; dependencies would need a venv bootstrap, which is an unapproved package install. |
| Minimum Python | 3.11 | `tomllib`. The machine runs 3.14 (not 3.12 as first assumed). |
| MCP implementation | Handwritten stdio server, protocol 2025-06-18 with negotiation | The SDK would be the only reason for dependencies; covered by real-process tests. |
| Contracts | Versioned dataclasses (`contract_version` 2.0) | Same reason as above (instead of Pydantic). |
| Config format | TOML | stdlib (instead of YAML). |
| Who sets data classification | Workspace `policy.toml`; request may only tighten; restricted paths force restricted; no file → `internal` | Fail closed; Claude cannot loosen policy. |
| Credentials | Plugin `sensitive` userConfig only; extra providers via `api_key_env`; never from config files | One consistent path; OS keyring is usually unavailable on headless WSL. |
| "Parallel" | Independent answers, run one after another | Two 6.6 GB models do not fit in 12 GB VRAM together. |
| Quality gate | Schema, `cannot_complete` status, compile, JSON parse, diff matches file, tests present | Concrete checks instead of length or phrase heuristics. |
| Per-prompt hook | Removed | Inference on every prompt added latency and cost without being asked for. |
| Tracing | JSONL without prompts or outputs | Enough for a local tool. |
| Benchmarks | Static checks; model code never executed | Keeps the "no execution" boundary. |

## Assumptions — status

| Assumption | Status |
|---|---|
| Local inventory `qwen3.5:9b`, `mimo-v2.6`, `granite4.2:8b` | **Verified** 6 Dec 2026 (Ollama 0.40.18). Discovery is still done at runtime. |
| All three models support schema-constrained JSON output | **Verified** (`format` + `think: false`). |
| Provider APIs vary | Handled: `response_format` fallback, two protocol shapes, error classification. |
| Capability-to-model assignments | **Hypotheses** until `hybrid-assist benchmark` has been run. |
| Hosted escalation works with a real provider | **Verified live** 7 Dec 2026 with FreeLLMAPI (tier 1): discovery, availability flags, chat and benchmark. |
| A hosted gateway's model list says which models work | **False.** FreeLLMAPI listed 326, served 89; one "available" model returned 404 (stale catalog). Handled by availability flags and unservable-model detection. |
| `/reload-plugins` restarts the MCP server | **False** for code-only changes. Status now reports stale server code. |
| The CLI sees plugin options | **False.** Only the MCP server receives them (and the keys). |

## Decisions made during FreeLLMAPI setup (7 December 2026)

| Decision | Choice | Why |
|---|---|---|
| Plugin options layout | Grouped by layer: ① Local, ② Tier 1, ③ Tier 2; Claude is the implicit last layer | The flat "hosted provider" list did not say where a gateway or its key belonged. |
| Hosted tiers | Two in plugin options (`hosted_*`, `hosted2_*`), more in `config.toml` | Tier 1 keeps the old option keys, so saved values and keys carried over. |
| Order within hosted | Strictly by tier; best-scoring model of each tier first; each tier gets one attempt even when `max_attempts` is lower | Without this, tier 2 never ran and a 50-model gateway meant 50 attempts. |
| Hosted model ids | Optional: empty = every model from `/models`; ids or globs narrow it | A gateway such as FreeLLMAPI has no single model id. |
| Model catalog | Discovered in the background at every launch; hosted lists cached in `catalog.json` for 6 h; stale cache used when a provider is down | One `/models` call per launch instead of one per task; no keys in the cache. |
| Who picks models | Rule-based router by default; Claude reads a compact catalog (12 per layer) only when a task needs a specific model | Reading 300 model lines costs more Claude tokens than delegation saves. |
| Unservable models | Provider `available: false` flags and "no key / not found / stale" answers set a model aside, remembered for the catalog TTL; up to 5 such skips are free | "Listed" is not "usable"; retrying them wasted the tier's attempt. |
| Machines without local models | `① Local · Use local models` option; unreachable Ollama skipped automatically | Hosted tiers then go first. |
| Hosted benchmarking | Opt-in (`include_hosted`), 2 s between calls, one model per family, candidates replaced until N answer, infrastructure failures not recorded | Free tiers rate-limit; three variants of one model fail together. |
| `policy init` | Refuses to write at a git root above the current folder unless `--here` or `--git-root` is given | It once created a policy covering every sibling project. |
| Gateway hijack of Claude | Status warns when `ANTHROPIC_BASE_URL` is set for Claude Code | FreeLLMAPI's "connect Claude Code" silently replaced the orchestrator with free models. |
| Local model at startup | Preload the best benchmarked local model when the plugin starts (`ollama_preload = auto`); same `num_ctx` as requests; 15-minute lease renewed every 10 min; freed on exit (EOF or SIGTERM); never forced back after a swap | The first delegation otherwise waited 5–15 s for the load. The lease means a crashed or disabled plugin cannot hold 6–7 GB of VRAM. |
| Context per layer (2.2) | Hosted tiers are sent up to 300,000 chars (FreeLLMAPI `auto` takes ~105k tokens); local models up to 24,000; files read up to 1 MB. Material too big for local goes straight to hosted; cut only when hosted is not allowed or no hosted model fits | Measured 7 Dec 2026: the 24,000-char cap cut a 300 KB log and a 148 KB doc short, so delegations came back partial and Claude redid them. |
| Minimum size (2.2) | Short-answer tasks (review, debugging, log analysis, summary, extraction) on under 8,000 chars return `no_delegation` with no model call; `independent` or explicit `models` override | Measured: a 1 KB diff review cost more Claude tokens and twice the time when delegated. |
| Cheap verification (2.2) | The plugin checks evidence quotes against the material and reports it with the other gate checks and whether the material was complete; tool text tells Claude to spot-check with Grep, not re-read | Measured: Claude re-read every file to verify, which cost as much as doing the task. |
| Located evidence (2.3) | One verbatim line per finding; the server finds it in the files and returns `file:line`; when all are found Claude is told not to search again | Round-2 log runs still spent most Claude usage on 4–6 Grep calls confirming quotes the server had already matched. |
| Log condensing (2.4) | Logs over 20,000 chars are condensed by line shape for log_analysis/debugging; original line numbers kept; the too-small rule judges the size before condensing | The 300 KB log was ~186k FreeLLMAPI tokens; `auto` timed out after 107 s and `gpt-oss-120b` refused it, so Claude did the work anyway. Condensed: 5 KB, all clues kept, fits a local model. |
| Write to new file (2.4) | Opt-in (`write_new_files` or policy `allow_new_files = true`); policy `false` always wins; only new files, only inside the root, never via symlinked dirs, never in .git/.hybrid-assist/deny/restricted paths, only passing code/tests/docs, max 200 KB | Re-typing generated code is Claude's biggest cost on generation tasks (output tokens ~5x input). Keeps the "never changes existing files" guarantee. |
| Recommended FreeLLMAPI setting | Tier 1 Model id `auto, gpt-oss-120b` | Benchmarked 7/7 and 5/6; `auto` rotates around rate limits. |
| Summaries in parts (2.5) | A summary too big for the local model, with no hosted tier allowed, is done in parts that fit (`max_chunks`, default 8) and then combined; findings whose quote is found in the document rank first, one per quoted line, at most 15 | Cutting to 24,000 chars showed the model 16% of a 148 KB document and it missed every key fact; in parts it found all four (135 s) |
| Gateway errors that mix causes (2.5) | A 502 listing several upstream failures is temporary if any of them is a rate limit or timeout, even when one says `model_not_found` | FreeLLMAPI's `auto` was wrongly marked unservable for 6 h after one such reply |
| Config-file providers (2.5) | `[[hosted]]` providers are numbered after the configured plugin tiers (tier 1 when there are none) | Terminal-only users configure FreeLLMAPI in `config.toml`; it showed as "tier 3" |
| Terminal-only install (2.5) | Without Claude Code, `install.sh` sets up only the `hybrid-assist` command and prints next steps for it | Users without a Claude subscription can use local models for in-house work |

## Not promised
- Automatic hosted escalation does not guarantee lower cost or lower latency.
- Multiple models agreeing does not prove a result is correct.
- Secret scanning cannot detect every sensitive value.
- Advertised model capabilities are not benchmark-verified quality.
- The quality gate catches broken structure, not wrong logic. Claude's review is still required.
