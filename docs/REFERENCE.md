# Hybrid Assist: reference

By [Jeethendra Kumar](https://github.com/jeethk) · [github.com/jeethk/hybrid-assist](https://github.com/jeethk/hybrid-assist) · MIT License

The full reference. For an introduction, screenshots and the measured savings, start with the [README](../README.md).

Hybrid Assist is a Claude Code plugin. It lets Claude **delegate self-contained tasks to the local Ollama models on your own machine**, such as drafts, tests, reviews, log analysis, plans and extraction. When your data policy allows it, a task can **escalate automatically to a hosted model**. Delegated models return **validated proposals only**: they never write files and never run commands. Claude stays the engineer: it checks each proposal, fixes it and applies changes with its normal tools.

- **Local-first.** Models are discovered from Ollama at runtime, and each task is routed to the best model for its type.
- **Policy-controlled hosted escalation.** Hosted use happens only when it is enabled, a provider is configured, and the workspace's data classification allows it. Restricted data never leaves the machine. Secrets are redacted before any hosted request.
- **Quality gate.** Every result must match a JSON schema. Python must compile, JSON must parse, and diffs must match the real files. A result that fails escalates to the next model, within a bounded number of attempts and a time limit.
- **Multi-model collaboration.** `sequential` (draft, then a second model reviews it) and `independent` (two or more models answer separately and are compared).
- **No dependencies.** Only the Python 3.11+ standard library, so nothing has to be installed with pip.
- **Observable.** A JSONL trace is kept for each delegation (models, timings, escalations, policy decisions). It never records prompts or outputs.

Design and roadmap: [`Hybrid_Assist_2_0_Documentation/`](../Hybrid_Assist_2_0_Documentation/README.md).

---

## Install

Requirements: Python ≥ 3.11, Ollama with at least one chat model, Claude Code.

```bash
git clone https://github.com/jeethk/hybrid-assist.git
cd hybrid-assist
./install.sh            # interactive; asks before every change
./install.sh --check    # checks only, changes nothing
./install.sh --yes      # non-interactive, local-only defaults
./install.sh --manual   # MCP server only (no skills) via `claude mcp add`
./install.sh --uninstall
```

The installer does the following:

1. Runs the self-tests.
2. Finds Ollama. On WSL it also tries the Windows host address.
3. Validates the plugin.
4. Adds this folder as a local marketplace (`hybrid-assist-local`) and installs `hybrid-assist@hybrid-assist-local`.
5. Optionally saves a hosted provider. The API key is passed on stdin into Claude Code's secure storage.
6. Optionally links the `hybrid-assist` CLI into `~/.local/bin`.

Then restart Claude Code and run `/hybrid-assist:status`.

## Use it in Claude Code

### Who decides what

1. **Claude decides _whether_ to delegate.** Every request goes to Claude first. Delegation is not automatic: Claude hands off self-contained work (drafts, boilerplate, tests, log analysis, long-file summaries, extraction, second-opinion reviews) and does small edits, quick answers and anything involving secrets itself. Say "use hybrid-assist" or "delegate this" to ask for it explicitly.
2. **Hybrid Assist decides _where_.** Its router is rule-based (no model, no Claude tokens): workspace policy check → best local model → output check → hosted tier 1 → hosted tier 2 → back to Claude.
3. **Claude makes the final call.** Every result is an untrusted proposal. Claude verifies it against the code, fixes it, applies changes with its own tools and writes the answer.

Delegation saves Claude usage when the input is large (files are read by the server, not by Claude) or the output is long. For short tasks, calling and checking costs more than doing it, so Claude does those itself.

### Asking for it

You can also ask directly:

- "Use hybrid-assist to write pytest tests for `src/billing/invoice.py`."
- "Have a local model analyse `logs/app.log` and tell me the root cause."
- "Get an independent review of my diff from two local models."
- "Plan this refactor with hybrid_code_plan, then implement it."

Skills: `/hybrid-assist:delegate`, `/hybrid-assist:review`, `/hybrid-assist:status`, `/hybrid-assist:setup`.

### MCP tools

| Tool | What it does |
|---|---|
| `hybrid_delegate` | Runs a task with routing, validation and escalation. Strategies: `auto`, `direct`, `sequential`, `independent`, `local_only`. |
| `hybrid_review` | Reviews material (a diff, code or a proposal); `independent: true` gets two models plus a comparison. |
| `hybrid_code_plan` | Implementation plan for a multi-file change. |
| `hybrid_compare` | Same task on 2–4 models, with agreed and single-model findings. |
| `hybrid_route` | Shows the routing decision and policy outcome without calling a model. |
| `hybrid_capabilities` | Compact catalog of every usable model, grouped by layer (local, tier 1, tier 2), one line each; filter by `capability`. |
| `hybrid_status` | Provider health, escalation order, hosted model counts, workspace policy, circuit breakers, and warnings (stale server code, Claude itself routed through a gateway). |
| `hybrid_benchmark` | Runs the built-in benchmark to record verified capability evidence (local models; hosted with `include_hosted`). |
| `hybrid_draft` | Deprecated alias of `hybrid_delegate` (kept for 0.2 compatibility). |

Files are passed **by path** (`{"path": "src/x.py", "start_line": 40, "end_line": 90}`). The server reads them inside the workspace, which costs Claude no output tokens. Files outside the workspace and deny-listed files (`.env*`, keys, `*credentials*`, `*secret*`, `.ssh/`, `.git/`, `*.tfstate`, …) are never read.

## Terminal CLI

```bash
hybrid-assist status                       # health, models, policy
hybrid-assist delegate "Write a slugify function" -t code_generation -l python
hybrid-assist delegate "Root cause?" -t log_analysis -f logs/app.log
hybrid-assist delegate "Review" -t code_review -f src/app.py -s independent
git diff | hybrid-assist delegate "Review this diff" -t code_review --stdin
hybrid-assist route "Fix the bug" -t debugging -f src/app.py   # no model call
hybrid-assist benchmark                    # several minutes; records verified evidence
hybrid-assist benchmark --hosted           # also hosted models (needs hosted settings in this shell, see below)
hybrid-assist models --capability coding   # catalog grouped by layer
hybrid-assist policy init --here           # create .hybrid-assist/policy.toml in this folder
hybrid-assist traces -n 20
```

**The terminal CLI does not see the plugin options.** Claude Code passes them, including API keys from secure storage, only to the MCP server it starts. Run hosted benchmarks from Claude (`hybrid_benchmark` with `include_hosted`), or export `HYBRID_ASSIST_HOSTED_ENABLED`, `HYBRID_ASSIST_HOSTED_BASE_URL` and `HYBRID_ASSIST_HOSTED_API_KEY` in the shell first.

**`policy init` inside a bigger git repository** asks where the policy should go: `--here` (this folder only) or `--git-root` (everything in the repository). It never picks the repository root silently.

## Data policy (when can anything leave the machine?)

The classification of each request is the **strictest** of three sources:

1. The workspace policy, `<project>/.hybrid-assist/policy.toml` (`hybrid-assist policy init`). **Without a policy file, the default is `internal`.**
2. The request's `classification`. Claude can make it stricter, never looser.
3. Paths: a file matching `restricted_paths`, or inline content for a deny-listed path, makes the request `restricted`.

| Classification | Hosted inference |
|---|---|
| `public` | allowed (when hosted is enabled and a provider is configured) |
| `internal` | only with `allow_hosted_internal = true` in the workspace policy |
| `restricted` | never |

Even when hosted use is allowed:

- secrets are redacted first (AWS/GitHub/OpenAI/Anthropic/Slack/Google/Stripe keys, JWTs, bearer tokens, URL passwords, `password=`-style assignments);
- a request that contains a private key is not sent at all;
- a broken policy file makes the workspace `restricted` (fail closed).

Redaction is pattern-based and cannot catch everything. The policy and context minimisation are the main controls.

## Configuration

Delegation walks through layers, and Claude is always the last one:

| Layer | What | Plugin options (titles start with) |
|---|---|---|
| ① Local | Ollama on your machine. Tried first. The best local model is preloaded when the plugin starts (see *Startup and GPU memory*). Turn local off with `① Local · Use local models` on machines that cannot run models; an unreachable Ollama is skipped automatically. | `① Local ·` |
| ② Hosted tier 1 | First hosted fallback, e.g. FreeLLMAPI. Tried when the local result fails validation or no local model fits. | `② Tier 1 ·` |
| ③ Hosted tier 2 | Second hosted fallback. Tried only when tier 1 fails or is unavailable. Optional. | `③ Tier 2 ·` |
| Claude | When every layer fails, Hybrid Assist returns no result (or a flagged partial one) and Claude does the task itself. | (nothing to configure) |

**Model id is optional.** Leave it empty and Hybrid Assist asks the provider's `/models` endpoint for every model it offers (useful for gateways such as FreeLLMAPI that front many free providers behind one key), skips non-chat models (embeddings, image, audio), and guesses capabilities from the names until a benchmark verifies them. Or give ids or globs, comma-separated (`auto`, `*llama*,*qwen*`). Exact ids are used even when the provider has no `/models` endpoint.

**Model catalog.** On every launch the MCP server asks Ollama and each hosted provider for their models in the background, and caches hosted lists in `~/.local/state/hybrid-assist/catalog.json` for `catalog_ttl_seconds` (default 6 h). If a provider cannot be reached, its last cached list is used. The cache never contains keys.

**Who decides.** The deterministic router picks from the catalog for free (no Claude tokens). Claude only reads the catalog (`hybrid_capabilities`, filtered by capability) when a task needs a particular model, then names it in `models`. Within a hosted tier the best-scoring model is tried; a gateway with 50 models still costs one attempt per tier.

`② ③ Hosted tiers · Enable` switches both hosted tiers on or off. Hosted tiers are used only when the workspace policy allows hosted inference. Each hosted tier gets one attempt, even if `max_attempts` is lower. `hybrid_status` shows the active order as `escalation_order`.

| Setting | Where |
|---|---|
| Ollama URL, default classification, hosted tiers 1 and 2 + their **API keys** | Plugin options: `/plugin` → Installed → hybrid-assist → Configure options. Keys go to secure storage. |
| Per-project data policy | `<project>/.hybrid-assist/policy.toml` |
| Tuning, hosted providers beyond tier 2 (tried after it, in file order), capability overrides | `~/.config/hybrid-assist/config.toml` (template: [`config/config.example.toml`](../config/config.example.toml)) |

Precedence for each key: plugin option → `HYBRID_ASSIST_<KEY>` environment variable → `config.toml` → default. API keys are never read from config files. Extra providers name an environment variable with `api_key_env`.

Restart Claude Code (or reconnect with `/mcp`) after changing plugin options.

**After changing the plugin's code, run `/mcp` → hybrid-assist → Reconnect.** `/reload-plugins` re-reads skills and the manifest but does not restart an MCP server that is already running, so the old code keeps serving. `hybrid_status` shows `server.started` and warns when the code on disk is newer than the running server.

### Startup and GPU memory

Claude Code starts the plugin's MCP server when the plugin is enabled (at launch, or when you enable it). The server then, in the background:

1. asks Ollama which models are installed and each hosted provider which models it offers (no GPU memory used);
2. **preloads one local model** (`① Local · Preload model at startup`, default `auto`: the best benchmarked local model), so the first delegation does not wait 5–15 s for the load. It loads with the same context size requests use (`ollama_num_ctx`), because Ollama reloads a model whose context size changes.

The preloaded model is held for the session on a 15-minute lease that the server renews every 10 minutes, and freed (`keep_alive: 0`) when Claude Code or the plugin stops. If the server ever disappears without a clean exit, Ollama frees the memory when the lease runs out. A disabled plugin has no server, so nothing is loaded. If another model needs the GPU (one fits in 12 GB), the preloaded one is swapped out and not forced back; it loads again on next use.

The plugin never starts Ollama itself. If Ollama is not running, the local layer is skipped and tasks start at hosted tier 1. Set the option to `off` to load models only on first use, or to a model name such as `qwen3.5:9b`. `hybrid_status` shows the result under `preload`.

### Listed is not the same as usable

Gateways list more models than they can serve. Hybrid Assist handles that in three ways:

- **Provider flags.** A model the provider marks `available: false` (FreeLLMAPI: `unavailable_reason: no_key`) is switched off when the list is fetched, without being called.
- **Unservable answers.** A reply such as "no key configured for their platform", "model not found" or "catalog entry looks stale" marks the model unservable. It is not retried, it is remembered in the catalog for `catalog_ttl_seconds`, and the next model in the same tier is tried at no cost to the tier's attempt (up to 5 such skips). `hybrid_capabilities` with `refresh: true` forgets these, e.g. after adding keys in the gateway.
- **Rate limits** (HTTP 429) are temporary: one retry, then the next layer. In a benchmark a rate-limited model is skipped and nothing is recorded against it.

Capabilities of hosted models are guessed from names until benchmarked: everything by default, coding-first for `*coder*`/`*codestral*`/`*devstral*`, lower priority for tiny models (0.6B–4B, but not mixture-of-experts names like `26b-a4b`), and never for `*guard*`/`*embed*` models.

### When it saves Claude usage (measured)

On 7 Dec 2026 we measured four tasks with headless Claude Code, with and without the plugin. Version 2.1 **cost more Claude usage than doing the tasks directly** (+31% to +58% at API prices), because Claude re-read every file to check the proposal, big files were cut to 24,000 characters, and small tasks paid the overhead of a tool call. Version 2.2 changes three things:

| Change | Setting | Default |
|---|---|---|
| Hosted tiers get whole files. Local models still get what fits their context window; material too big for them goes straight to a hosted tier (or is cut, when hosted is not allowed). | `hosted_max_context_chars`, `max_context_chars`, `max_file_bytes` | 300,000 / 24,000 / 1,000,000 |
| Reviews, summaries, log analysis and extraction of small material are declined (`no_delegation`) without calling a model: reading it yourself is cheaper. A second opinion (`independent`) or explicit `models` overrides it. | `min_delegate_chars` (0 = off) | 8,000 |
| The result says what the plugin already checked, including **evidence quotes found in the material** (k/n), and whether the model saw the whole material, then tells Claude to spot-check a few cited lines with Grep instead of re-reading everything. | | |

Version 2.3 goes further: the delegated model must quote one verbatim source line per finding (summaries list each key fact with its source sentence), and the plugin attaches the `file:line` where it found each quote. When every quote is found, Claude is told not to search for them again and to judge the conclusions from the quoted lines; findings marked `NOT found` are the only ones to check. A cut result says how much of the material the model saw (e.g. 99%).

Version 2.4 adds two more:

- **Log condensing** (`condense_logs_over`, default 20,000 chars; 0 = off). For log analysis and debugging, a large log is condensed before any model sees it: lines are grouped by shape (timestamps, numbers and ids masked), rare shapes are kept whole, and each frequent shape keeps its first, middle and last line with a count and line range. Original line numbers are kept, so evidence is still located in the real file. On our 300 KB test log this kept 41 of 4,002 lines (1.8% of the size) and every clue, so the task fits a local model and spends no free hosted quota. Real logs vary more, so expect less shrinkage.
- **Summaries in parts** (2.5; `max_chunks`, default 8). When a document is too big for the local model and no hosted tier is allowed, the local model summarises it in parts that fit its context, then combines the part summaries. Findings whose quote is found in the document come first, each quoted line once. A 148 KB design document took 7 parts and 135 s on `granite4.2:8b` and kept every key decision, number and risk (before 2.5 the model saw only the first 16% and missed them all). A hosted tier, when allowed, still gets the whole document in one call (9 s with FreeLLMAPI `auto`).
- **Write to a new file** (opt-in: plugin option `④ Files · Write new files`, or `allow_new_files = true` in a workspace policy). `hybrid_delegate` with `write_to` saves a draft that passed every check (code, tests or docs) to a new file, so Claude reviews it instead of re-typing it. Output tokens cost about five times input tokens, and typing out a test file was 60–85% of Claude's cost on that task. It never overwrites, never writes outside the workspace or through a symlinked directory, never into `.git`, `.hybrid-assist`, deny-listed or restricted paths, and writes at most 200 KB. A workspace policy can forbid it with `allow_new_files = false`.

It still pays off only when Claude does not redo the work: hand over big material by path without reading it first, or ask for long output (tests, boilerplate).

## FreeLLMAPI

FreeLLMAPI is a local gateway (by default at `http://127.0.0.1:31415`) that puts many free model providers behind one OpenAI-compatible key. Set it up as tier 1:

| Option | Value |
|---|---|
| ② Tier 1 · Provider name | `FreeLLMAPI` |
| ② Tier 1 · API protocol | `openai` |
| ② Tier 1 · Base URL | `http://127.0.0.1:31415/v1` |
| ② Tier 1 · Model id | empty (every usable model) or, recommended, `auto, gpt-oss-120b` |
| ② Tier 1 · API key | your FreeLLMAPI key |

Measured on 7 Dec 2026 (7-task benchmark): FreeLLMAPI listed 326 models, of which 89 were usable (237 had no upstream key). `auto`, FreeLLMAPI's own router, passed 7/7 and avoids per-model rate limits by switching upstream providers; `gpt-oss-120b` passed 5/6 and was the fastest (1–4 s); `qwen3.8-27b` and `gemini-3.5-flash` were rate-limited within a few calls. Pinning tier 1 to `auto, gpt-oss-120b` is the most reliable choice.

> **Do not use FreeLLMAPI's "connect Claude Code" button (`npx freellmapi setup-claude`) for this setup.** It writes `ANTHROPIC_BASE_URL` and `ANTHROPIC_MODEL=auto` into Claude Code's `settings.json`, so Claude itself is then answered by free models instead of your Claude subscription, and the orchestrator is no longer Claude. Hybrid Assist only needs the tier 1 options above. `hybrid_status` warns when Claude Code's environment contains `ANTHROPIC_BASE_URL`. To undo it, remove the `env` block from that `settings.json` (on Windows: `C:\Users\<you>\.claude\settings.json`) and restart that Claude Code.

## How routing works

The router is deterministic; no LLM is used to decide routing. For the task's capability (for example, `code_generation` needs `coding`), it scores every available model:

- base priority;
- +30 if the model is configured for that capability;
- benchmark evidence: up to +20 for a high pass rate, down to −20 for a low one;
- +8 if the model is already loaded in VRAM (no model swap).

Models whose context window is too small, models with an open circuit breaker, embedding-only models, and hosted models the policy does not allow are excluded.

Initial hypotheses for your models, until benchmarked:

| Model | Capabilities |
|---|---|
| `qwen3.5:9b` | coding, review, reasoning |
| `mimo-v2.6` | reasoning, writing, review, summaries |
| `granite4.2:8b` | logs, extraction, summaries |

On a 12 GB GPU, local models run **one at a time**, so `independent` means *separate answers*, not simultaneous ones. Switching models costs about 5–11 s of load time.

## Development

```bash
python3 -m unittest discover -s tests -t tests     # 137 tests, no dependencies, ~2 s
claude plugin validate .
```

Live check against Ollama: `scripts/hybrid-assist delegate "..."`. To verify the MCP server by hand:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | bash scripts/run_mcp.sh
```

## Limits (stated honestly)

- A delegated draft is not guaranteed to save Claude usage (see *When it saves Claude usage*). It helps only when the material is large or the output long, and Claude spot-checks instead of redoing the work.
- Agreement between models is not proof of correctness.
- The quality gate catches broken structure (syntax, schema, diffs that don't apply), not wrong logic. Claude's review is still required.
- Capability hypotheses are starting points. Run `hybrid-assist benchmark` to replace them with evidence.
- Free hosted tiers are rate-limited. A tier that is rate-limited is skipped for that task, so results depend on the time of day and on the gateway's keys.
- A hosted model's capabilities are guessed from its name until it is benchmarked; most `/models` endpoints report ids and context sizes, not quality.
