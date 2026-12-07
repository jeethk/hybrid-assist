<img src=".claude-plugin/icon.png" alt="Hybrid Assist icon" width="96" align="right">

# Hybrid Assist

**By [Jeethendra Kumar](https://github.com/jeethk)** · [github.com/jeethk/hybrid-assist](https://github.com/jeethk/hybrid-assist) · [MIT License](LICENSE)

**Let the models on your own machine do the heavy reading and typing, and keep Claude for the thinking.**

Hybrid Assist is a plugin for [Claude Code](https://code.claude.com) and a terminal tool. It hands self-contained jobs to cheaper models: reading a 300 KB log, summarising a long document, drafting a test file. Those models are local Ollama models first, then free hosted models (for example through FreeLLMAPI) if your data policy allows it. Hybrid Assist checks the answer before anyone relies on it.

- **With Claude Code** (Claude Pro, Max or an API key), Claude stays in charge. It decides what to hand off, gets back a checked proposal, spot-checks it and finishes the job. In our measurements this cut the Claude usage of the tasks that suit it by **about half**.
- **Without any Claude subscription**, the `hybrid-assist` command runs the same jobs in your terminal with your local models, so in-house development works fully offline. Free hosted models are optional.

![How Hybrid Assist works](docs/images/how-it-works.svg)

---

## Contents

1. [Why it exists](#why-it-exists)
2. [Who it is for](#who-it-is-for)
3. [Install](#install)
4. [Configure](#configure)
5. [Using it in Claude Code](#using-it-in-claude-code)
6. [Using it without Claude](#using-it-without-claude)
7. [FreeLLMAPI: free hosted models](#freellmapi-free-hosted-models)
8. [What it does to every task](#what-it-does-to-every-task)
9. [Savings report](#savings-report)
10. [Privacy and safety](#privacy-and-safety)
11. [Limits](#limits)
12. [More documentation](#more-documentation)
13. [Author and license](#author-and-license)

---

## Why it exists

A lot of what a coding assistant does is bulk work: reading a long log to find three lines that matter, skimming a 150 KB design document, typing out 300 lines of tests. With Claude, every character read and written counts against your plan's usage limits (or your API bill). Output is the expensive part: it costs about five times as much as input.

Most developers already have a GPU that can run an 8–9 B model, and there are free hosted models too. Those models are good enough for bulk work but not trustworthy on their own. Hybrid Assist joins the two:

| Who | Does what |
|---|---|
| **Claude** | Decides what to hand off. Reviews the result, fixes it and applies changes. Talks to you. |
| **Hybrid Assist** | Checks the data policy, reads the files itself, shrinks big inputs, picks the best model, checks the answer, and escalates when an answer fails. Costs no tokens. |
| **Local / free models** | Do the reading and typing. |

## Who it is for

| You have | Use | What you get |
|---|---|---|
| **Claude Pro / Max or an API key** + a GPU with Ollama | Claude Code plugin | Claude delegates bulk work to local models (and FreeLLMAPI when allowed) and reviews the results. Big reads and long drafts use less of your Claude usage. |
| **Claude Pro / Max or an API key**, no GPU | Claude Code plugin, local layer off | The same, with FreeLLMAPI (or any OpenAI- or Anthropic-style API) doing the work. |
| **No Claude subscription** + a GPU with Ollama | `hybrid-assist` terminal command | Local models do log analysis, summaries, test drafts, reviews and plans, with the same checks. Fully offline. Good for in-house work on private code. |
| **No Claude subscription**, no GPU | `hybrid-assist` + FreeLLMAPI | Free hosted models through the same command and checks. Only for code you are allowed to send out. |

> Can Claude Code itself run on free models, with no Claude at all? FreeLLMAPI can route Claude Code to free models. We measured it: Claude Code on free models passed only 1–3 of 4 tasks, and some runs hit our 15-minute limit. Hybrid Assist is built on the opposite idea: a strong orchestrator directing cheap workers. Without Claude, use the terminal command instead.

## Install

**Requirements:** Python 3.11 or newer (nothing to `pip install`), and [Ollama](https://ollama.com) with at least one chat model (or a hosted provider). [Claude Code](https://code.claude.com) is optional.

```bash
git clone https://github.com/jeethk/hybrid-assist.git
cd hybrid-assist
./install.sh            # interactive: explains and asks before every change
```

Or, with Claude Code only (no installer, no terminal command), straight from GitHub:

```bash
claude plugin marketplace add jeethk/hybrid-assist
claude plugin install hybrid-assist@hybrid-assist-local
```

Other modes: `./install.sh --check` (checks only, changes nothing), `--yes` (non-interactive, local-only defaults), `--manual` (MCP server only, no skills) and `--uninstall`.

The installer:

1. runs the 138 self-tests;
2. finds Ollama (on WSL it also tries the Windows host);
3. **if Claude Code is installed**, adds this folder as a plugin marketplace and installs the `hybrid-assist` plugin, optionally saving a hosted provider (the key goes to Claude Code's secure storage);
4. links the `hybrid-assist` command into `~/.local/bin`.

Without Claude Code it sets up only the terminal command and says so.

Any Ollama chat model works. Our measurements used three on a 12 GB GPU: `qwen3.5:9b` (code), `granite4.2:8b` (logs, summaries) and `mimo-v2.6` (reasoning, writing). Run `hybrid-assist benchmark` once so routing is based on measured results, not guesses from names.

## Configure

### 1. Plugin options (Claude Code)

`/plugin` → **Installed** → **Hybrid Assist** → **Configure options**. The options are grouped by layer, in the order tasks escalate:

![Plugin options in Claude Code](docs/images/cc-plugin-options.svg)

| Group | Set it when | Typical value |
|---|---|---|
| **① Local** | Always, if this machine runs Ollama. Turn *Use local models* off on machines without a GPU. | URL `http://127.0.0.1:11434`; preload `auto` |
| **② Tier 1** | You want a free hosted fallback, such as FreeLLMAPI ([below](#freellmapi-free-hosted-models)). | Base URL, model `auto, gpt-oss-120b`, key |
| **③ Tier 2** | Optional second hosted fallback (any OpenAI- or Anthropic-style API). | |
| **④ Files** | You want checked drafts (tests, code, docs) saved straight to **new** files, so Claude reviews them instead of re-typing them. | `true` saves the most usage |

API keys go to Claude Code's secure storage and are never shown again. After changing options, run `/mcp` → `plugin:hybrid-assist:hybrid-assist` → **Reconnect**.

![The MCP server in /mcp](docs/images/cc-mcp-server.svg)

### 2. Per-project data policy

Nothing is sent to a hosted model unless the project allows it. Without a policy file, a project counts as `internal` and stays on your machine. To allow free hosted models for a project:

```bash
cd your-project
hybrid-assist policy init --here      # creates .hybrid-assist/policy.toml
# then set:  allow_hosted_internal = true      (or classification = "public")
```

![Creating a project policy](docs/images/cli-policy.svg)

| Classification | Hosted models |
|---|---|
| `public` | allowed |
| `internal` (default) | only with `allow_hosted_internal = true` |
| `restricted` | never, whatever else is set |

### 3. Check it

In Claude Code, run `/hybrid-assist:status`; in a terminal, run `hybrid-assist status`.

![/hybrid-assist:status in Claude Code](docs/images/cc-status.svg)

![hybrid-assist status in a terminal](docs/images/cli-status.svg)

## Using it in Claude Code

Claude sees nine tools and four skills (`/hybrid-assist:delegate`, `:review`, `:status`, `:setup`):

![The plugin's tools](docs/images/cc-mcp-tools.svg)

Delegation is Claude's choice. It hands off work that pays off (big logs, long documents, whole files, long output) and does small edits and quick answers itself. To ask for it explicitly, say "use hybrid-assist":

- "Use hybrid-assist to find why orders-svc returns 503s. The log is `logs/orders-svc.log`."
- "Use hybrid-assist to create `tests/test_billing.py` for `src/billing.py`."
- "Have hybrid-assist summarise `docs/design.md` for a manager."
- "Get an independent review of my diff from two local models."

**A 300 KB log, analysed by a local model and checked by Claude.** Claude never read the log. It got the local model's findings with each quote already located (`file:line`), checked a few lines with `grep`, and corrected the model on one point:

![Log analysis via Hybrid Assist in Claude Code](docs/images/cc-logs-plugin.svg)

**A new test file, written by the plugin.** The local model's draft did not compile, so Hybrid Assist escalated to FreeLLMAPI. That draft passed the checks and was saved as a new file. Claude reviewed it and ran it, and all 15 tests passed. Claude also says plainly that the source file left the machine (the project's policy allowed it):

![Writing a test file via Hybrid Assist](docs/images/cc-tests-plugin.svg)

## Using it without Claude

The `hybrid-assist` command runs the same pipeline as the plugin: policy check, routing, the same checks and escalation. You read the result instead of Claude.

```bash
hybrid-assist status                                   # health, models, policy
hybrid-assist delegate "Root cause of the 503s?" -t log_analysis -f logs/app.log
hybrid-assist delegate "Summarise for a manager" -t summarization -f docs/design.md
hybrid-assist delegate "Write pytest tests" -t test_generation -l python \
    -f src/billing.py --write-to tests/test_billing.py
git diff | hybrid-assist delegate "Review this diff" -t code_review --stdin -s independent
hybrid-assist models --capability coding               # what can do what
hybrid-assist benchmark                                # measure your local models (a few minutes)
```

Task types: `code_generation`, `test_generation`, `code_review`, `debugging`, `log_analysis`, `summarization`, `extraction`, `documentation`, `planning`, `general`.

**Log analysis, local model only (32 s, no network).** The 4,002-line log was condensed to 41 lines, keeping every rare line. All 5 evidence quotes were found in the real file:

![Local log analysis](docs/images/cli-logs-local.svg)

**A 148 KB document on an 8 B model.** It doesn't fit in one call, so it is summarised in 7 parts and the parts are combined. Every key decision, number and risk is there, backed by a real line of the document:

![Chunked summary on a local model](docs/images/cli-summary-chunked.svg)

**A test file saved straight to disk** (`--write-to` only ever creates new files):

![Writing a new file](docs/images/cli-write.svg)

**It says no when doing it yourself is cheaper or nothing can run it:**

![Small review declined](docs/images/cli-review-declined.svg)

![No model available](docs/images/cli-no-model.svg)

**Hosted models from the terminal.** The plugin options exist only inside Claude Code, so terminal users add a hosted provider in `~/.config/hybrid-assist/config.toml` and keep the key in an environment variable:

```toml
hosted_enabled = true

[[hosted]]
name = "FreeLLMAPI"
api_type = "openai"
base_url = "http://127.0.0.1:31415/v1"
model = "auto, gpt-oss-120b"
api_key_env = "FREELLMAPI_KEY"      # export FREELLMAPI_KEY=... in your shell; never put the key in the file
```

To run with no local GPU at all, also set `ollama_enabled = false` (or `export HYBRID_ASSIST_OLLAMA_ENABLED=false`):

![Hosted-only status](docs/images/cli-status-hosted-only.svg)

## FreeLLMAPI: free hosted models

**What it is.** FreeLLMAPI is a gateway you run on your own machine (by default at `http://127.0.0.1:31415`). You give it the free-tier API keys you have collected from model providers. It puts them all behind **one OpenAI-compatible endpoint and one key**, and its `auto` model picks a working upstream for each request, switching away from rate-limited ones.

**Why it helps here.** A local 8–9 B model has a small context (we send it at most 24,000 characters) and makes more mistakes. Hosted models such as `gpt-oss-120b` take about 100k tokens and are often stronger, but free tiers have rate limits. Hybrid Assist uses each where it fits:

- When a local answer fails the checks, the task **escalates** to FreeLLMAPI automatically.
- Material too big for a local model (a whole design document) goes **straight to FreeLLMAPI** in one call: 9 s instead of 135 s in 7 parts locally.
- Machines **without a GPU** can use FreeLLMAPI as their only layer.
- Nothing goes out unless the project's policy allows it, and secrets are redacted first.

**How to set it up:**

1. Install and start FreeLLMAPI (see its own documentation), add your providers' free keys in its web UI, and create a FreeLLMAPI API key.
2. In Claude Code, open `/plugin` → Hybrid Assist → **Configure options** and fill in tier 1:

   | Option | Value |
   |---|---|
   | ② Tier 1 · Provider name | `FreeLLMAPI` |
   | ② Tier 1 · API protocol | `openai` |
   | ② Tier 1 · Base URL | `http://127.0.0.1:31415/v1` |
   | ② Tier 1 · Model id | `auto, gpt-oss-120b` (recommended) |
   | ② Tier 1 · API key | your FreeLLMAPI key |

   Terminal-only users: use the `[[hosted]]` block shown [above](#using-it-without-claude).
3. Allow hosted models in the projects where that's acceptable (`allow_hosted_internal = true`).
4. Check with `/hybrid-assist:status` or `hybrid-assist status`. Tier 1 should say `ready=True`:

   ![Models by layer](docs/images/cli-models.svg)

**Why pin `auto, gpt-oss-120b`?** FreeLLMAPI listed 326 models in our test, but only 89 could be served (the rest had no upstream key), and some heavy routes took 50–120 s. In a 7-task benchmark, `auto` passed 7/7 and `gpt-oss-120b` passed 5/6 and answered in 1–4 s. With this pin, the 148 KB summary took **9 s** (on the unpinned "fusion" route it took 50–80 s).

> **Don't press FreeLLMAPI's "connect Claude Code" button** (`npx freellmapi setup-claude`) if you have a Claude subscription. It rewrites Claude Code's `settings.json` so that Claude Code itself is answered by free models, which removes Claude as the orchestrator. Hybrid Assist only needs the tier-1 options above. `/hybrid-assist:status` warns you if Claude Code has been redirected. To undo it, remove the `env` block from `~/.claude/settings.json` and restart Claude Code.

## What it does to every task

1. **Policy check.** Each request gets the strictest classification from the project policy, the request and the file paths. Restricted data never leaves the machine.
2. **Reads files itself.** Files are passed by path, so Claude spends no tokens reading them. Secret files (`.env*`, keys, credentials, `.ssh/`, `.git/`) and files outside the project are never read.
3. **Shrinks big inputs.** Logs over 20,000 characters are condensed by line shape: rare lines are kept whole, and repeated lines are collapsed with counts and the original line numbers. Our 300 KB log became 5.4 KB. A document too big for the local model goes whole to a hosted tier, or is summarised in parts when no hosted tier is allowed.
4. **Routes by rules, not by a model.** Each model is scored on its capability for the task type, its benchmark evidence, its context size and whether it is already loaded in the GPU. No tokens are spent deciding.
5. **Checks the answer.** It must match a JSON schema. Python must compile, JSON must parse, diffs must apply, and every quoted line of evidence is looked up in the real files (`found at logs/app.log:1701`, or `NOT found`).
6. **Escalates on failure.** Local → tier 1 → tier 2, within a time and attempt budget. If everything fails, Claude (or you) does the task.
7. **Saves new files, optionally.** A checked draft from code, test or doc generation can be written to a new file (never overwriting, never outside the project, never into `.git` or secret paths, at most 200 KB).
8. **Declines when it wouldn't pay off.** A review or summary of less than about 8 KB is declined in 0.1 s, because Claude reading it directly is cheaper.

Every call leaves a one-line trace (models, timings, escalation, policy decision) in `~/.local/state/hybrid-assist/traces.jsonl`. Traces never record prompts or outputs.

## Savings report

We measured real Claude Code sessions (headless `claude -p`, Opus, Claude Pro account) on the same tasks, with and without the plugin. Each run was checked for a correct answer. Cost is Claude Code's own API-price figure for the session. On a Pro or Max plan you don't pay per token, but a lower figure means less of your usage limit spent. Full method and raw numbers: [`docs/SAVINGS_REPORT.md`](docs/SAVINGS_REPORT.md).

![Claude usage per task](docs/images/chart-cost.svg)

| Task (version 2.4) | Claude alone | + Ollama, then FreeLLMAPI | + FreeLLMAPI only (no GPU) |
|---|---|---|---|
| Root cause from a 300 KB log | $0.189 · 24 s | **$0.100 (−47%)** · 47 s | **$0.097 (−49%)** · 23 s |
| Summary of a 148 KB design doc | $0.226 · 17 s | **$0.062 (−73%)** · 92 s | **$0.094 (−58%)** · 104 s* |
| Review of a 1 KB diff | $0.059 · 9 s | declined, Claude reviews it itself | declined |
| Write a new test file | $0.13–0.19 · 32 s | about the same (see below) | about the same |

\* The summary runs used FreeLLMAPI's slow "fusion" route. With the model pinned to `auto, gpt-oss-120b` the same summary takes about 9 s. In both summary setups the document went to FreeLLMAPI, because it is too big for one local call, so the gap between $0.062 and $0.094 is run-to-run variation.

![Time per task](docs/images/chart-time.svg)

**What this means:**

- **Big input: about half the Claude usage.** The plugin reads, condenses and analyses the material, so Claude never loads it. Every one of these runs gave a correct answer.
- **It costs time.** A local 8 B model is slower than Claude, so expect +20 to +70 s per task on a 12 GB GPU. FreeLLMAPI with `auto` is about as fast as Claude.
- **Small tasks: no saving, so it declines them.** In version 2.1, delegating the 1 KB review cost up to twice as much as Claude doing it. Since 2.2, reviews and summaries of small material are declined without calling a model.
- **Test files: not proven yet.** In 4 measured runs Claude chose to write the file through the plugin only once. That run cost $0.152, against $0.13–0.19 for Claude alone, because Claude then edited the draft five times. The write path itself works (15/15 tests passed in the session above), but we can't claim a saving for it.
- **What made the difference.** Version 2.1 cost *more* than Claude alone (+19% to +43%): Claude re-read every file to check the proposals, and big files were cut to fit. Versions 2.2–2.4 send hosted models the whole file, decline tiny jobs, locate every evidence quote so Claude doesn't re-read, and condense logs.
- **Small sample.** 70 measured sessions over 3 versions, with 2–3 runs per bar. Treat the percentages as direction and size, not as precise figures.

## Privacy and safety

- **Local by default.** Without a project policy that allows hosted models, nothing leaves your machine.
- **Restricted stays local**, whatever else is configured. A broken policy file counts as restricted (fail closed).
- **Secrets are redacted** before any hosted request (cloud keys, GitHub/OpenAI/Anthropic/Slack/Stripe tokens, JWTs, bearer tokens, passwords in URLs or assignments). A request containing a private key is not sent at all. Redaction uses patterns and can miss things; the policy is the main control.
- **Model output is untrusted.** It's always labelled as a proposal. Models never run commands. The only file action is the opt-in creation of new files, with the limits above.
- **Keys are never printed.** Status shows `key=set` or `missing`. Plugin keys live in Claude Code's secure storage; terminal keys live in environment variables, never in config files.

## Limits

- It saves Claude usage only on big input or long output, and only when Claude spot-checks instead of redoing the work.
- The checks catch broken structure (schema, syntax, diffs that don't apply, invented quotes), not wrong reasoning. Someone, Claude or you, still has to review.
- Local 8–9 B models are slower than Claude and make more mistakes, and on one 12 GB GPU they run one at a time.
- Free hosted tiers are rate-limited and change over time. Results depend on the time of day and on your gateway's keys.
- Model capabilities are guessed from names until you run `hybrid-assist benchmark`.

## More documentation

- [`docs/REFERENCE.md`](docs/REFERENCE.md): every tool, option, CLI command, routing rule and setting.
- [`docs/SAVINGS_REPORT.md`](docs/SAVINGS_REPORT.md): the measurement method and all numbers.
- [`config/config.example.toml`](config/config.example.toml): advanced settings, extra hosted providers, capability overrides.
- [`Hybrid_Assist_2_0_Documentation/`](Hybrid_Assist_2_0_Documentation/README.md): architecture, decisions and assumptions.

**Development:** `python3 -m unittest discover -s tests -t tests` (138 tests, standard library only, about 2 s) and `claude plugin validate .`.

## Author and license

Hybrid Assist was designed and built by **[Jeethendra Kumar](https://github.com/jeethk)**.

- Source, issues and releases: [github.com/jeethk/hybrid-assist](https://github.com/jeethk/hybrid-assist)
- Bug reports and ideas: [open an issue](https://github.com/jeethk/hybrid-assist/issues)

Released under the [MIT License](LICENSE), © 2026 Jeethendra Kumar. FreeLLMAPI, Ollama and Claude Code are separate projects with their own licenses and terms.
