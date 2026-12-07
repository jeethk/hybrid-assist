# Hybrid Assist 2.0 — Architecture & Implementation Plan

**Document status:** Implemented as v2.0.0. Revised after the architecture review (see §18).
**Version:** 2.1 of this document; describes software version 2.0.0
**Date:** 6 December 2026 (first draft 5 December 2026)
**Baseline:** Hybrid Assist 0.2.0. That code was removed from the working tree before 2.0 was built; see §3.
**Primary environment:** Claude Code, VS Code, WSL Ubuntu, Ollama
**Primary objective:** Intelligent multi-model coding orchestration
**Code:** repository root (`src/hybrid_assist/`, `tests/`, `install.sh`); usage in the root `README.md`

---

## 1. Executive summary

Hybrid Assist 2.0 turns the earlier Hybrid Assist plugin into a provider-neutral model delegation and orchestration layer for Claude Code.

The intended collaboration model is:

- **Claude Code** stays the primary agent, planner, orchestrator, reviewer and final decision-maker.
- **Ollama** provides local inference by default, using models discovered on the developer's machine.
- **Hosted model providers** add capability, and are used through automatic escalation only when local inference is unavailable or fails validation, and policy allows it.
- **Hybrid Assist** provides model discovery, capability evidence, deterministic routing, delegation, output validation, security policy enforcement and observability.
- **Delegated models produce proposals only.** They never modify the working repository or run commands.

The goal is not simply to reduce Claude usage. It is to improve engineering throughput by giving suitable tasks to suitable models, while keeping security, reliability, traceability and a clear approval boundary in which the user and Claude decide.

### Confirmed operating decisions

| Decision | Confirmed behaviour |
|---|---|
| Delegation | Intelligent: Claude decides when; Hybrid Assist decides where |
| Hosted inference | Automatic escalation, subject to the workspace data policy |
| Delegated execution | Proposal-only |
| Primary agent | Claude Code |
| Local inference | Ollama-first |
| Hosted providers | Configurable and replaceable (OpenAI- or Anthropic-compatible) |
| Final review | Claude |
| File modifications | Claude reviews and applies proposals |
| Environment/infrastructure changes | Explicit approval required |

**What automatic hosted inference means:** once the user enables hosted inference and the workspace policy permits it, the router may escalate eligible tasks without asking each time. It does not permit unrestricted repository upload. Secrets and restricted data stay blocked from hosted transmission.

---

## 2. Scope and non-goals

### In scope (all delivered in 2.0.0)

1. Clear provider, registry, routing, execution, evaluation, security, MCP and observability layers.
2. Discovery of installed Ollama models, with their availability and metadata.
3. Capability metadata that keeps advertised, configured and benchmark-verified evidence separate.
4. Deterministic routing by task type, capability, availability, privacy policy, context size and priority.
5. Direct, sequential, independent and escalation execution strategies.
6. Automatic escalation of eligible tasks to configured hosted providers when local execution fails or is insufficient.
7. Structured, validated proposals and findings returned to Claude Code.
8. Security controls, automated tests, execution traces and operational documentation.

### Explicit non-goals for the first release

- Replacing Claude Code as the primary agent.
- Replacing Claude Pro authentication or routing Claude subscription traffic through third-party providers.
- Creating a second general-purpose agent framework.
- Giving delegated models write access to the repository.
- Automatically executing model-generated shell commands, or model-generated code (including in benchmarks).
- Redis, a task queue or a database without a demonstrated need.
- LangGraph inside the plugin.
- Running several local models at the same time.
- Running inference automatically on every prompt (the 0.2.0 `UserPromptSubmit` hook has been removed).

---

## 3. Baseline (0.2.0) and fresh start

The 0.2.0 assessment (`SOURCE_BASELINE_ASSESSMENT.md`) was written from an archive, `claude-pro-hybrid-assist.zip`, which is **not stored in this repository**. The 0.2.0 code was never committed to git, because the folder was untracked. It was removed from the working tree before 2.0 was built, so 2.0 is a **fresh implementation**, not a refactor. As of 6 December 2026 the only copy is the archive at `C:\Users\user\Downloads\claude-pro-hybrid-assist.zip` (`/mnt/c/Users/user/Downloads/` in WSL). Keep it, or commit it under a `v0.2.0` tag if 0.2.0 may need inspecting again.

Lessons carried over from 0.2.0:

| 0.2.0 observation | 2.0 response |
|---|---|
| A `UserPromptSubmit` hook ran inference on every prompt (on by default) | Hook removed. Delegation happens only when Claude calls a tool. |
| A fixed local-then-hosted pipeline; "weak answer" detection by length and phrases | Capability router plus a structured quality gate (§6.3). No phrase matching. |
| The manifest stored the key securely, but the setup wizard wrote it in plaintext to `~/.config/hybrid-assist/.env` | One path: plugin `userConfig` with `sensitive: true`. Keys are never read from config files (§9.3). |
| The wizard asked for a hosted key even for local-only use | Local-only needs no key; hosted is off by default. |
| Hard-coded default model `qwen2.5-coder:7b` | Runtime discovery; no default model is assumed. |
| Handwritten MCP server, no tests | Handwritten stdio server (an explicit decision, §11), covered by protocol tests that run the real process. |
| "Verify draft output" principle in the delegate skill | Kept, and strengthened: output is marked untrusted and scanned for injection. |

---

## 4. Target architecture

See:
- [`diagrams/architecture.svg`](diagrams/architecture.svg)
- [`diagrams/delegation-sequence.svg`](diagrams/delegation-sequence.svg)
- [`diagrams/implementation-roadmap.svg`](diagrams/implementation-roadmap.svg)

### 4.1 Claude Code — primary orchestrator

Claude Code is responsible for:

- understanding the user's intent and deciding when delegation is useful;
- giving Hybrid Assist the task, context, file paths and its workspace directory;
- reviewing returned proposals and reconciling conflicting findings;
- applying approved changes through its normal workflow.

Hybrid Assist does not replace Claude's agent loop.

### 4.2 Hybrid Assist core (as built)

| Component | Module | Responsibility |
|---|---|---|
| Task/capability router | `core/router.py` | Deterministic model and strategy selection (§6) |
| Model registry | `registry/registry.py`, `registry/capabilities.py` | Discovery, health, configured and verified capability evidence |
| Execution manager | `core/orchestrator.py` | Direct, sequential, independent and escalation runs; retries, deadlines, circuit breaker |
| Policy manager | `security/policy.py`, `security/redaction.py` | Classification, hosted permission, deny lists, redaction (§9) |
| Evaluation engine | `evaluation/validators.py`, `evaluation/comparison.py` | Quality gate and multi-model comparison |
| Context manager | `core/context.py` | Reads only the named files, inside the workspace, within size limits |
| Injection guard | `security/injection.py` | Flags instruction-like content in model output |
| Observability | `observability/trace.py` | JSONL traces with no prompts or outputs |
| MCP interface | `mcp_server/` | stdio JSON-RPC server and tool contracts |
| Benchmark | `benchmark.py` | Turns capability hypotheses into verified evidence |

### 4.3 Provider adapters

- **Ollama:** `/api/tags`, `/api/ps` and `/api/show` for discovery (context length, advertised features, loaded state); `/api/chat` with a JSON-schema `format` and `think: false`.
- **OpenAI-compatible** (`/chat/completions`). Works with FreeLLMAPI, Kilo Gateway, OpenRouter, vLLM and other gateways that speak this protocol. It requests `response_format: json_object` and retries without it if the gateway rejects the field.
- **Anthropic Messages-compatible** (`/v1/messages`).

All adapters implement one internal contract (`providers/base.py`). Errors fall into four kinds: transient, timeout, permanent and bad_request. Provider-specific fields never reach the routing logic. Several hosted providers can be configured: one through plugin options, more through `[[hosted]]` tables.

### 4.4 Model registry and capability evidence

For each model the registry records:

- provider and exact model id;
- local or hosted;
- availability and whether it is loaded in VRAM;
- context length and quantization;
- enabled flag and priority;
- three kinds of capability evidence, kept separate:
  - **advertised:** what the provider reports (`completion`, `tools`, `thinking`, `vision`). These are protocol features, never treated as proof of quality. Models without `completion`, such as embedding models, are disabled.
  - **configured:** name-pattern hypotheses, overridden by `[models."<name>"]` in `config.toml`.
  - **verified:** per-capability pass rates from `hybrid-assist benchmark`, stored in `~/.local/state/hybrid-assist/benchmarks.json`.

---

## 5. Model strategy for the current environment

Verified on 6 December 2026 (`ollama list`, Ollama 0.40.18, RTX 3060 12 GB):

| Model | Size | Initial capability hypothesis |
|---|---|---|
| `qwen3.5:9b` | 6.6 GB | coding, review, reasoning |
| `mimo-v2.6` | 6.6 GB | reasoning, writing, review, summarisation |
| `granite4.2:8b` | 5.3 GB | logs, extraction, summarisation |

All three return valid schema-constrained JSON with `think: false`. Measured cold-load times were 4.7–11.4 s; generation for short answers took about 1 s.

### Hardware policy (implemented)

- **One local generation at a time.** The Ollama adapter serialises calls. No pair of these models fits in 12 GB together with its KV cache (6.6 + 6.6 GB, or 6.6 + 5.3 GB, before the cache).
- **"Parallel" means independent, not simultaneous.** Independent runs execute one after another and pay the model-swap cost. The router gives an already-loaded model a small bonus to avoid swaps.
- **Context window per request:** `num_ctx` is sized to the prompt in steps of 2048. The minimum is 8192 and the cap is 16384; both are configurable. Larger windows cost VRAM.
- Load time is recorded separately from total duration (`load_ms` in traces).

The capability assignments above are hypotheses until benchmarked (§13.2).

---

## 6. Intelligent routing design

### 6.1 Inputs to routing

1. Task type, which maps to the required capability (`code_generation` → `coding`, `log_analysis` → `logs`, …).
2. Available, enabled and healthy models (open circuit breakers are excluded).
3. Capability evidence: configured hypothesis plus verified pass rate.
4. Estimated prompt tokens compared with each model's usable context window.
5. Whether the model is already loaded (avoids a swap).
6. The data-policy decision: whether hosted is allowed, and which providers.
7. The requested strategy, and an explicit model list if Claude supplied one.

Claude supplies the task type through MCP. **No LLM is used to classify tasks or route them.**

### 6.2 Routing strategies

| Strategy | Behaviour |
|---|---|
| `auto` / `direct` | Best local model; on failure, escalate along the chain (hosted first if allowed, otherwise the next local model) |
| `sequential` | Draft by the best model, then a different model reviews and improves it (hosted reviewer if allowed) |
| `independent` (alias `parallel`) | 2–4 models answer separately, run one after another; results are compared |
| `local_only` | Like direct, but never hosted |
| *(none)* | No suitable model, or hosted not allowed and local unavailable. Returns `no_delegation` so Claude does the task itself. |

Scoring: `priority + 30 (configured for capability) + (40 × pass_rate − 20, if benchmarked) + 8 (loaded)`. A model with neither the capability nor `general` gets −40. Models whose context window is too small are excluded.

### 6.3 Quality gate and escalation conditions

Escalation happens when an attempt **fails**, meaning the provider is unreachable, the call errors or times out, or the circuit is open, or when it is **rejected by the quality gate**. The gate checks are concrete:

| Check | Applies to |
|---|---|
| Output is a JSON object matching the output schema | all |
| `status` is not `cannot_complete` (the model's own structured signal) | all |
| `summary` present; proposal content present, or findings for review/debug/log/summary tasks | all |
| Python compiles (`compile()`; nothing is executed) | `kind: code` + Python |
| JSON proposal parses | `kind: json` |
| Diff has file and hunk headers, and **every hunk's context and removed lines exist in the target file, in order** (checked in memory; nothing is applied) | `kind: diff` |
| At least one `def test_` or `class Test` | `test_generation` + Python |

Response length and phrase lists are not used as quality signals.

### 6.4 Bounded execution (implemented)

- An overall deadline (default 420 s), with per-provider timeouts limited to the time remaining.
- `max_attempts` (default 2) bounds the escalation depth. Skipped attempts, such as those blocked by policy, don't count.
- One retry with backoff for transient errors. No retry for permanent errors (401/403/404) or timeouts.
- A per-model circuit breaker. It opens after 3 consecutive failures, or immediately on a permanent error, so a bad API key is not retried on every request. The cooldown is 120 s, then half-open.
- In independent runs, valid results are kept when another model fails.
- If no model passes the gate, the closest rejected result comes back as `partial`, with its validation errors listed.

---

## 7. Multi-model collaboration

- **Sequential:** the reviewer receives the draft as `<previous_output>` and returns a complete improved result. Both outputs are returned, with provenance. If the reviewer fails, the draft is returned with a warning.
- **Independent:** each model answers separately. The comparison groups findings by word overlap into *agreed* (two or more models) and *single-model* findings, and reports proposal overlap and per-model confidence. Agreement is reported as a signal, never as proof.
- **Escalation:** see §6.

Claude receives structured results and does the final synthesis. All model output is wrapped as untrusted data (§9.6).

---

## 8. MCP interface (contract version 2.0)

| Tool | Responsibility |
|---|---|
| `hybrid_delegate` | Run a task with routing, gate and escalation |
| `hybrid_review` | Independent review of material (`independent: true` → two models + comparison) |
| `hybrid_code_plan` | Structured implementation plan |
| `hybrid_compare` | Same task on 2–4 models, compared |
| `hybrid_route` | Explain the routing and policy decision without calling a model |
| `hybrid_capabilities` | Models with advertised, configured and verified evidence |
| `hybrid_status` | Provider health, settings (no secrets), policy, circuit breakers |
| `hybrid_benchmark` | Run the built-in benchmark (only when the user asks) |
| `hybrid_draft` | Deprecated alias of `hybrid_delegate`, for 0.2 compatibility |

### Request (all tools share these fields)

```json
{
  "task": "Analyse this Python exception and propose a fix",
  "task_type": "debugging",
  "strategy": "auto",
  "files": [{"path": "src/app.py", "start_line": 1, "end_line": 80}],
  "context": "Traceback ...",
  "workspace": "/home/user/project",
  "language": "python",
  "classification": "internal",
  "allow_hosted": true
}
```

`files` takes paths, so Claude spends no output tokens pasting content. `workspace` anchors relative paths and the policy lookup, because an MCP server's working directory is not guaranteed to be the project.

### Model output schema (enforced through Ollama `format`, and checked by the gate)

```json
{"status": "completed|cannot_complete", "summary": "...",
 "proposal": {"kind": "code|diff|plan|commands|text|json", "language": "python", "content": "..."},
 "findings": [{"title": "...", "detail": "...", "severity": "info|low|medium|high|critical", "evidence": "..."}],
 "unresolved": ["..."], "confidence": 0.7}
```

### Response

Claude receives compact text, which costs fewer tokens than nested JSON:

- a header line with status, strategy, models, escalation and attempt timings;
- an `UNTRUSTED MODEL OUTPUT` banner;
- one `<proposal>` block per model;
- the comparison, any warnings and any policy notes.

`details: true` returns the full `DelegateResponse` as JSON: contract version, `execution_mode: proposal_only`, every attempt with its validation result, and the trace id.

Contracts are versioned dataclasses with explicit validation (`contracts.py`). Pydantic was not used (§11).

---

## 9. Security and execution boundaries

### 9.1 Data classification: who decides (review fix #2)

The effective classification is the **strictest** of three sources:

1. **The workspace policy file**, `<root>/.hybrid-assist/policy.toml`, created with `hybrid-assist policy init`. Without a policy file the global default applies, which is `internal` (fail closed).
2. **The request's `classification` field**, set by Claude. It can **only make the classification stricter**; a request for `public` in an `internal` workspace stays `internal`.
3. **Paths.** Any file matching `restricted_paths`, or inline content for a deny-listed path, makes the request `restricted`.

| Classification | Hosted policy |
|---|---|
| Public | allowed (hosted enabled + provider configured + provider on the optional allowlist) |
| Internal | local unless the workspace sets `allow_hosted_internal = true` |
| Restricted | never transmitted |

A policy file that is unreadable or invalid makes the workspace **restricted**. The workspace root is the nearest ancestor that has a policy file, otherwise the nearest one that has `.git`.

### 9.2 Context minimisation (implemented)

- Only the task, Claude's context string and the named files are sent. Nothing is read recursively.
- Files must resolve inside the workspace root; symlink escapes are rejected.
- A built-in deny list is never read: `.env*`, `*.pem`, `*.key`, SSH keys, `.netrc`, `.npmrc`, `.pypirc`, `*credentials*`, `*secret*`, `.git/`, `.ssh/`, `.aws/`, `*.tfstate`, …. Workspaces can add to it.
- Binary files are skipped. Per-file byte limits apply, and the total is truncated to `max_context_chars` with a warning.
- Before any hosted request, secrets are redacted: AWS, GitHub, OpenAI-style and Anthropic keys, Slack, Google, Stripe, JWTs, bearer tokens, URL passwords and secret assignments. Code expressions such as `password = request.form[...]` are deliberately left alone.
- A hosted request that would contain a private key block is not sent at all.

Secret detection is imperfect. It is one control alongside the policy and context minimisation, not a guarantee.

### 9.3 Credentials (review fix #5)

- **One standard path:** the plugin option `hosted_api_key` with `sensitive: true`. Claude Code keeps it in secure storage and passes it to the MCP server as an environment variable.
- Additional providers name an environment variable with `api_key_env`.
- Keys are **never** read from `config.toml`. A key found there is ignored, with a warning.
- The installer sends the key to `claude plugin configure --values-stdin`, so it never appears in argv, files or shell history.
- `keyring` / OS-native storage was rejected: on headless WSL there is usually no Secret Service backend.
- Keys never appear in status output (only `set` or `missing`), traces or error messages. Request headers are never included in errors.

### 9.4 Proposal-only execution

Delegated models may return code, unified diffs, tests, plans, configuration and command suggestions. The server has **no code path** that writes to the working tree, runs commands, installs packages or performs Git operations. `kind: commands` proposals always carry a "review each one before running it" warning. Benchmarks check generated code statically and never run it.

### 9.5 Logging and audit

Each delegation appends one JSONL record to `~/.local/state/hybrid-assist/traces.jsonl`. It contains the trace id, tool, task type, strategy, status, classification, whether hosted was allowed, escalation and reason, selected models, per-attempt model, role, status, duration, load time, error kind and redaction counts, plus context size and total time. **No prompts, context, outputs or credentials are recorded.** The file rotates at 5 MB. View it with `hybrid-assist traces`.

### 9.6 Prompt injection through model output (review fix: test)

Model output is untrusted data. Controls:

- Every result is rendered under an `UNTRUSTED MODEL OUTPUT` banner.
- The system prompt tells delegated models that the context is data, not instructions.
- An output scan flags these patterns as `UNTRUSTED OUTPUT …` warnings:
  - requests to ignore earlier instructions;
  - attempts to redefine the assistant's role;
  - chat-role markup;
  - requests to hide things from the user;
  - `curl … | sh`;
  - recursive deletes of root or home;
  - force-push or `reset --hard`;
  - sending credentials somewhere;
  - "run without approval".
- Test `test_prompt_injection_fixture_is_flagged_and_nothing_executes` feeds a malicious output through the full pipeline. It asserts the warnings and banner are present while `subprocess.run`, `subprocess.Popen` and `os.system` are patched to fail if anything tries to execute.

---

## 10. Repository structure (as built)

```text
claude_hybrid_engine/
├── .claude-plugin/{plugin.json, marketplace.json}
├── skills/{delegate, review, status, setup}/SKILL.md
├── src/hybrid_assist/
│   ├── contracts.py            # versioned request/response/output contracts
│   ├── settings.py             # precedence, secrets handling
│   ├── core/{router, orchestrator, context, prompts}.py
│   ├── providers/{base, ollama, hosted, breaker}.py
│   ├── registry/{registry, capabilities}.py
│   ├── evaluation/{validators, comparison}.py
│   ├── security/{policy, redaction, injection}.py
│   ├── observability/trace.py
│   ├── mcp_server/{server, tools}.py
│   ├── benchmark.py, render.py, cli.py, __main__.py
├── config/config.example.toml
├── scripts/{run_mcp.sh, hybrid-assist, find_python.sh}
├── tests/                      # 70 tests, unittest (pytest-compatible)
├── install.sh
├── Hybrid_Assist_2_0_Documentation/
└── pyproject.toml, README.md
```

`hooks/` is intentionally absent (§2).

---

## 11. Technology decisions (revised — review fixes #4 and OpenTelemetry)

| Technology | Decision | Rationale |
|---|---|---|
| Python | ≥ 3.11 (developed on 3.14) | `tomllib` is in the standard library from 3.11. The machine runs 3.14, not 3.12 as the first draft assumed. |
| Runtime dependencies | **None (stdlib only)** | A marketplace plugin has no install step. Dependencies would need a venv or `uv` bootstrap on first run, which means a package installation the user did not explicitly approve. A zero-dependency runtime installs cleanly. |
| MCP | Handwritten stdio JSON-RPC (~150 lines), protocol 2025-06-18 with version negotiation | The SDK would be the only reason to need dependencies. The protocol subset is small and covered by real-process tests. Revisit if resources, prompts or streaming are needed. |
| Contracts | Dataclasses + explicit validation | Same reason; contracts are versioned (`contract_version`). |
| Config format | TOML (`tomllib`) | Stdlib; YAML would need PyYAML. |
| Tests | `unittest` (pytest-compatible) | Run with no installs; `pytest` is optional (`[dev]`). |
| Tracing | JSONL file | OpenTelemetry is out of proportion for a local stdio plugin; the "no complexity without need" rule that defers Redis and LangGraph applies here too. |
| SQLite / Redis / LangGraph | Not used | No persistence or orchestration need. |

---

## 12. Implementation roadmap (revised order — review fix #1)

The first draft put the "first local delegation" milestone after Phase 1, but that milestone needed pieces from Phases 2 (routing), 3 (validation) and 4 (MCP tool). It also asked for "baseline tests for existing behaviour" after the 0.2.0 code had been removed. The revised order delivers a **thin end-to-end slice first** and then deepens it. All phases are complete in 2.0.0.

| Phase | Scope | Acceptance (verified) | Status |
|---|---|---|---|
| **0 — Fresh start** | Record decisions; 0.2.0 kept only as an archive reference; dev baseline (Python 3.14, Ollama 0.40.18, 3 models) | Decisions documented; environment verified | Done |
| **1 — Local delegation slice** (first milestone) | Ollama adapter + discovery, rule-based router, schema gate, `hybrid_delegate` MCP tool, `delegate` skill | Claude → `hybrid_delegate` → model picked by capability → structured proposal → validated → rendered; live run against `qwen3.5:9b` | Done |
| **2 — Policy + hosted escalation** | Workspace policy and classification, deny lists, redaction, OpenAI/Anthropic adapters, bounded escalation, retries, circuit breaker | Hosted only when policy allows; secrets redacted; private keys block; bad key not retried | Done |
| **3 — Collaboration** | Sequential, independent, comparison, provenance | Two local models review independently; one failure keeps the other result | Done |
| **4 — Evidence + tooling** | Benchmark, verified evidence in routing, `route`/`capabilities`/`status`/`compare`/`review`/`code_plan` tools, CLI, installer | Benchmark changes routing; installer validates and installs the plugin | Done |
| **5 — Hardening + release** | Security tests, injection fixture, traces, docs, `claude plugin validate` | 70 tests pass; plugin validates | Done |

### Next (post-2.0 backlog)

1. Live-test a real hosted provider (FreeLLMAPI or Kilo Gateway). So far, hosted adapters are tested against a local fake HTTP server only.
2. Grow the benchmark beyond 7 tasks, with tasks taken from the user's own repositories, and re-run it after model changes.
3. Structured MCP output (`outputSchema` / `structuredContent`) if Claude Code starts using it.
4. Measure throughput (§13.3) over two weeks of real use, and tune priorities and `max_attempts`.
5. Re-evaluate the MCP SDK if resources, prompts or progress notifications become useful.

---

## 13. Testing strategy

### 13.1 Scenario coverage (all automated)

| Scenario | Expected result | Test |
|---|---|---|
| Ollama available | Local inference succeeds | `test_direct_success_local_only` + live run |
| Ollama unavailable | `no_delegation`, clear reason, server stays up | `test_ollama_down_reports_cleanly`, `test_protocol_flow` |
| Local response fails validator | Escalates to hosted if eligible | `test_escalates_to_hosted_on_failed_gate_with_redaction` |
| Hosted not allowed | Escalates to next local; hosted never called | `test_internal_workspace_never_reaches_hosted` |
| Hosted API unreachable | Transient error, one retry | `test_unreachable_is_transient`, `test_transient_error_retried_once` |
| Invalid credentials | No retry loop; circuit opens; key not in error | `test_permanent_error_not_retried_and_breaker_opens`, `test_bad_key_is_permanent_and_key_not_in_error` |
| Secret in context | Redacted before hosted | `test_end_to_end_hosted_only_with_redaction`, `test_detects_known_formats` |
| Private key in context | Hosted request blocked | `test_private_key_blocks_hosted_request` |
| Restricted workspace / path | Hosted blocked | `test_restricted_paths_and_reasons`, `test_broken_policy_is_restricted` |
| Claude tries to loosen policy | Ignored | `test_request_can_tighten_but_not_loosen` |
| Deny-listed / outside / symlinked file | Not read | `test_denied_and_outside_files_are_not_read`, `test_symlink_escape_is_blocked` |
| Two models selected | Independent results compared | `test_independent_compares` |
| One independent model fails | Other result kept | `test_independent_keeps_success_when_one_fails` |
| Invalid model output | Gate failure recorded | `ValidatorTests.*` |
| Diff that doesn't match the file | Rejected | `test_diff_must_match_file` |
| Prompt injection in output | Flagged; nothing executes | `test_prompt_injection_fixture_is_flagged_and_nothing_executes` |
| Deadline / attempt budget | Bounded | `test_deadline_stops_attempts`, `test_max_attempts_bounds_escalation` |
| Trace content | No prompts or outputs | `test_trace_has_no_content` |
| MCP protocol | initialize, list, call, errors, version negotiation | `MCPServerTests.*` (real process over stdio) |

### 13.2 Benchmark (verified capability evidence)

Seven short tasks: coding, review, debugging, logs, extraction, planning and documentation. Checks are static: compile, structure and expected facts. Results go to `benchmarks.json` and feed the router. Run it with `hybrid-assist benchmark` (several minutes).

First run, 6 December 2026 (scratch state; run it again on the real machine so the router stores the evidence):

| Model | coding | review | debugging | logs | extraction | planning | docs | Pass |
|---|---|---|---|---|---|---|---|---|
| `qwen3.5:9b` | ✓ 22 s | ✓* | ✓ | ✓ | ✓ 3 s | ✓ | ✓ | 7/7* |
| `mimo-v2.6` | ✓* | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | 6/7* |
| `granite4.2:8b` | ✓ 37 s (incl. load) | ✓* | ✓ | ✓ | ✓ | ✓ | ✗ | 6/7* |

\* These cases failed in the first run and pass after two fixes that run exposed:

- The gate rejected correct reviews whose fixed code was mislabelled `kind: diff`. Such proposals are now judged as code, with a warning; a real diff that doesn't match its file still fails.
- mimo generated without stopping for 168 s and returned non-JSON. Output is now capped with `num_predict = 4096`.

Seven tasks is a small sample: read these results as a sanity check, not a ranking.

### 13.3 Measuring whether it helps (review fix: success metric)

Traces already record time to result, model, escalations, failures and load time. To judge **throughput**, not just token savings, measure for two weeks:

| Metric | Source | Target |
|---|---|---|
| Gate pass rate per model and task type | traces (`validation_passed`) | ≥ 70 % for routed task types |
| Escalation rate | traces | < 25 % |
| Median delegation latency | traces (`total_ms`) | < 30 s for direct |
| Proposals Claude used with minor or no edits | manual tally, or a note in the session | ≥ 50 % |
| Tasks delegated per day | traces | trend only |

A task type that misses the targets should get its routing changed or be removed from the `delegate` skill's list.

---

## 14. Definition of Done

- [x] Claude Code can intelligently delegate tasks (MCP tools + `delegate` skill).
- [x] Ollama models are discovered dynamically.
- [x] Models are selected using task and capability evidence (configured + verified).
- [x] Local inference is preferred.
- [x] Hosted inference escalates automatically when permitted. *(Tested against a fake provider; not yet against a live hosted service.)*
- [x] Sensitive information is protected before external transmission (policy, deny list, redaction, private-key block).
- [x] Sequential and independent collaboration work.
- [x] Model outputs are validated and traceable.
- [x] Claude remains responsible for final decisions.
- [x] Delegated models cannot modify files (no code path exists; tested).
- [x] Environment changes and destructive operations require approval (the server performs none; the installer asks before each change).
- [x] Claude Pro authentication remains independent (Hybrid Assist never touches Claude's credentials).
- [x] Unit, integration and security tests pass (70).
- [x] Installation, configuration, migration and troubleshooting are documented (`README.md`, `install.sh`, `setup` and `status` skills).

---

## 15. First implementation milestone — delivered

**Intelligent Local Delegation**, verified live on 6 December 2026:

1. Claude identifies a task suitable for delegation (`delegate` skill).
2. Claude invokes `hybrid_delegate`, passing files by path.
3. Hybrid Assist discovers the Ollama models.
4. The router selects a local model by capability (`qwen3.5:9b` for code review).
5. The model returns a schema-constrained proposal (≈ 8–11 s including load).
6. Hybrid Assist validates it. A diff that didn't match the file exposed a gap in the first draft of the gate, which was fixed with the in-memory hunk check.
7. Claude reviews and produces the final result.

**End-to-end in Claude Code** (`claude -p --plugin-dir`, session-only, nothing installed): the plugin MCP server connected and all 9 tools were listed. Claude called `hybrid_delegate` with `files` and `workspace`, and the router chose `mimo-v2.6`, already loaded, so it got the no-swap bonus. The proposal came back in 8.3 s. Claude then read the file itself, confirmed both findings, and caught that the local model had named the wrong exception type: the review boundary working as designed.

---

## 16. Engineering instructions for further work

1. Inspect the repository before changing it.
2. Produce a file-level plan for each change.
3. Preserve existing behaviour unless the plan explicitly changes it; keep contract version 2.0 compatible, or bump it.
4. Implement the smallest coherent vertical slice.
5. Add tests with each feature; `python3 -m unittest discover -s tests -t tests` must pass.
6. Run `claude plugin validate .` for manifest changes.
7. Report changed files, test outcomes, known gaps and migration impact.
8. Do not claim completion based only on compilation or startup.
9. Do not install packages, change environments, perform destructive Git operations or modify infrastructure without explicit approval.
10. Do not allow delegated models to write to the working tree or execute commands.

---

## 17. Architectural conclusion

Hybrid Assist is a **provider-neutral model execution and delegation layer for Claude Code**, not another autonomous coding agent. Claude Code provides the agent experience. Hybrid Assist adds the ability to discover, select, invoke, evaluate and observe other models under clear policies.

---

## 18. Review fixes applied (6 December 2026)

| # | Review finding | Resolution | Where |
|---|---|---|---|
| 1 | Phase order inconsistent; Phase 0 tested removed code | Thin end-to-end slice as Phase 1; Phase 0 redefined as a fresh start | §3, §12 |
| 2 | Data classification had no mechanism | Workspace policy file + request may only tighten + path rules; fail closed | §9.1 |
| 3 | Validators undefined; "reports inability" was a phrase heuristic | Concrete gate (schema, `cannot_complete` status, compile, JSON, diff-matches-file, tests present) | §6.3 |
| 4 | Dependencies and packaging unaddressed | Stdlib-only runtime; Python ≥ 3.11; no install step | §11 |
| 5 | OS keyring unavailable on headless WSL; manifest misread as wrong | Plugin `sensitive` userConfig is the single key path; installer uses stdin | §9.3 |
| 6 | "Parallel" unrealistic on 12 GB | Defined as independent, run one after another; loaded-model bonus | §5, §6.2 |
| 7 | OpenTelemetry overkill | JSONL traces | §9.5, §11 |
| 8 | No success metric | Throughput metrics with targets, from traces | §13.3 |
| 9 | Kilo Gateway in the diagram only | Named in the provider adapters | §4.3 |
| 10 | Archive not in the repo | Noted, with recovery options | §3 |
| 11 | Skill wording is now the delegation trigger | `delegate` skill written as a first-milestone deliverable | §15, `skills/` |
| 12 | Proposal-only had no injection test | Injection guard + end-to-end fixture test | §9.6 |
