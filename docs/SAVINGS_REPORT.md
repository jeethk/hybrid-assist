# Hybrid Assist: savings report

By [Jeethendra Kumar](https://github.com/jeethk) · [github.com/jeethk/hybrid-assist](https://github.com/jeethk/hybrid-assist) · MIT License

Measured on 7 December 2026, Hybrid Assist versions 2.1, 2.2 and 2.4. This report has the method, every measured session, and what the numbers do and don't show. The short version is in the [README](../README.md#savings-report).

## Method

- **Real Claude Code sessions.** Each run is one headless session, `claude -p "<task>" --output-format json`, on Opus with a Claude Pro account, in a fresh copy of the same small project. The installed plugin was turned off. The setup under test was loaded with `--mcp-config … --strict-mcp-config`, so every run saw exactly one configuration.
- **Neutral prompt.** Claude was told the tools exist and to "use them where their guidance says delegating pays off". It was never told to use them, so Claude decided whether to delegate, as it does in normal use.
- **Cost** is the `total_cost_usd` that Claude Code reports for the session, at API prices: input, cache writes, cache reads and output. On a Pro or Max plan you don't pay per token, but this is the best available measure of how much of your usage limit a session uses. Output costs about five times as much as input.
- **Correctness** was checked automatically for every run:
  - log: names the connection pool, the v2.3.1 deploy and the export endpoint;
  - summary: at least 3 of 30-day retention, PostgreSQL 16, the 250 ms target and the SDK risk;
  - review: finds both the SQL injection and the off-by-one;
  - test files: at least 6 tests, compile, and at least 90% pass under pytest.
- **Hardware:** a 12 GB GPU running Ollama (`qwen3.5:9b`, `granite4.2:8b`, `mimo-v2.6`) under WSL2. FreeLLMAPI ran on the same machine.

### Setups

| Setup | Claude | Plugin layers |
|---|---|---|
| Claude alone | Claude Pro | none |
| Claude + Ollama, then FreeLLMAPI | Claude Pro | ① local Ollama, ② FreeLLMAPI |
| Claude + FreeLLMAPI only | Claude Pro | ② FreeLLMAPI (local layer off: a machine without a GPU) |
| Claude Code on FreeLLMAPI | none: Claude Code itself routed to FreeLLMAPI's free models | none, local, or hosted |

### Tasks

| Task | Material | Expected answer |
|---|---|---|
| Log root cause | `logs/orders-svc.log`, 4,002 lines, 300 KB | connection leak in a new export endpoint plus a pool cut from 50 to 20 in deploy v2.3.1 |
| Design doc summary | `docs/event-platform-design.md`, 148 KB, four key facts hidden in filler text | 30-day retention, PostgreSQL 16, p99 below 250 ms, unmaintained SDK |
| Diff review | `changes/orders-pagination.diff`, 1 KB | SQL injection and an off-by-one in paging |
| Test file | `src/billing.py`, 1.7 KB | a pytest file (2.1–2.2: as a reply; 2.4: written to `tests/test_billing.py`) |

## Results by version

| Each cell: Ollama first / FreeLLMAPI only | 2.1 | 2.2 | 2.4 |
|---|---|---|---|
| Log root cause vs Claude alone ($0.189) | −9% / +16% | −39% / −21% | **−47% / −49%** |
| Summary vs Claude alone ($0.226) | +58% / +67% | −68% / −55% | **−73% / −58%** |
| Review vs Claude alone ($0.059) | delegated: −31% / +95% | declined | declined |
| All four tasks, total vs Claude alone ($0.638) | **+19% / +43%** (worse than Claude alone) | **−44% / −27%** | (task set changed) |

Percentages compare the mean cost of each setup with the pooled "Claude alone" mean for the same task, from every version's runs.

What changed between versions:

- **2.1 → 2.2:** hosted models get whole files (up to 300,000 characters) instead of 24,000; reviews and summaries under 8 KB are declined; the result lists what the plugin already checked, so Claude spot-checks instead of re-reading.
- **2.3:** every finding must quote one source line verbatim, and the plugin attaches `file:line` for each quote it finds.
- **2.4:** logs are condensed by line shape (the 300 KB log became 41 lines, 5.4 KB, so it fits a local model); checked drafts can be written to new files.
- **2.5** (after these measurements): documents too big for a local model, with no hosted tier allowed, are summarised in parts. The 148 KB document took 7 parts and 135 s on `granite4.2:8b` and kept every key fact. Before, the model saw only the first 16% and missed all four.

## Terminal tests (no Claude)

Run as a new user from a fresh `git clone` and `./install.sh --yes`, in an isolated home directory:

| Scenario | Result |
|---|---|
| Install on a machine with no Claude Code | terminal command only, with matching next steps |
| Log analysis, local only | correct root cause, 5/5 quotes found, 32 s |
| Summary of 148 KB, local only (2.5) | 7 parts + combine, 135 s, all 4 key facts, 11/15 quotes found |
| Summary of 148 KB, FreeLLMAPI `auto` | whole document in one call, 9 s, all 4 key facts, 4/4 quotes found |
| Log analysis, FreeLLMAPI only (no GPU) | correct root cause, 3 s, 4/4 quotes found |
| FreeLLMAPI configured in `config.toml` (no plugin options) | tier 1 ready, 9.9 s summary |
| Test file with `--write-to`, local `qwen3.5:9b` | new file written, 39 of 40 tests pass under pytest |
| Review of a 1 KB diff | declined in 0.1 s (`no_delegation`) |
| Ollama down, hosted not allowed | `no_delegation` straight away, with the reason |
| API key in any output | never; checked by searching every output for the key |

## Claude Code on free models

FreeLLMAPI can also stand in for Claude inside Claude Code. We measured that too:

- with no plugin, 3 of 4 tasks passed;
- with the plugin, 1–2 of 4 passed;
- several runs hit the 15-minute limit.

The free models are weaker orchestrators. They often didn't call the tools well, or looped. If you have no Claude subscription, use the `hybrid-assist` terminal command instead.

## Caveats

- **Small samples:** 2–3 runs per setup and task (70 sessions in total). Caching makes the first run of a series dearer than the later ones. Read the percentages as direction and size.
- **The two summary setups used the same hosted model**, because the document is too big for one local call. The gap between them is noise.
- **Writing test files is unproven.** Claude used `write_to` in only 1 of 4 runs ($0.152, with 5 follow-up edits), against $0.13–0.19 for Claude alone.
- **Time goes up with local models:** +20 to +75 s per task on a 12 GB GPU. FreeLLMAPI with `auto` is about as fast as Claude. The 2.4 summary runs went through FreeLLMAPI's slow "fusion" route (50–80 s), which is why `auto, gpt-oss-120b` is now the recommended pin.
- **One machine, one project, synthetic material.** Real logs repeat less, so condensing will shrink them less.
- **Free hosted tiers vary** with time of day and with the keys in your gateway.

## All sessions

The test-file rows count as passed after re-running the generated tests with real pytest. The first scoring used a stand-in runner without `pytest.mark.parametrize`, which marked them failed by mistake. Under pytest, the files passed 61/61, 60/60, 46/47, 66/66, 56/56 and 70/70. "n/a" costs are sessions answered by free models, so Claude Code's API-price figure doesn't apply.

| Version | Setup | Task | Runs | Passed | Mean cost | Mean time | Used the plugin |
|---|---|---|---|---|---|---|---|
| 2.1 | Claude alone | Log root cause (300 KB) | 2 | 2/2 | $0.185 | 25 s | 0/2 |
| 2.1 | Claude alone | Test file as reply | 2 | 2/2 | $0.152 | 44 s | 0/2 |
| 2.1 | Claude alone | Design doc summary (148 KB) | 2 | 2/2 | $0.190 | 18 s | 0/2 |
| 2.1 | Claude alone | Diff review (1 KB) | 2 | 2/2 | $0.049 | 9 s | 0/2 |
| 2.1 | Claude + Ollama, then FreeLLMAPI | Log root cause (300 KB) | 1 | 1/1 | $0.171 | 74 s | 1/1 |
| 2.1 | Claude + Ollama, then FreeLLMAPI | Test file as reply | 1 | 1/1 | $0.187 | 109 s | 1/1 |
| 2.1 | Claude + Ollama, then FreeLLMAPI | Design doc summary (148 KB) | 1 | 1/1 | $0.357 | 43 s | 1/1 |
| 2.1 | Claude + Ollama, then FreeLLMAPI | Diff review (1 KB) | 1 | 1/1 | $0.041 | 22 s | 1/1 |
| 2.1 | Claude + FreeLLMAPI only | Log root cause (300 KB) | 1 | 1/1 | $0.219 | 60 s | 1/1 |
| 2.1 | Claude + FreeLLMAPI only | Test file as reply | 1 | 1/1 | $0.201 | 46 s | 1/1 |
| 2.1 | Claude + FreeLLMAPI only | Design doc summary (148 KB) | 1 | 1/1 | $0.378 | 32 s | 1/1 |
| 2.1 | Claude + FreeLLMAPI only | Diff review (1 KB) | 1 | 1/1 | $0.115 | 15 s | 1/1 |
| 2.1 | Claude Code on FreeLLMAPI (no Claude) | Log root cause (300 KB) | 1 | 0/1 | n/a (free models) | 46 s | 0/1 |
| 2.1 | Claude Code on FreeLLMAPI (no Claude) | Test file as reply | 1 | 1/1 | n/a (free models) | 31 s | 0/1 |
| 2.1 | Claude Code on FreeLLMAPI (no Claude) | Design doc summary (148 KB) | 1 | 1/1 | n/a (free models) | 82 s | 0/1 |
| 2.1 | Claude Code on FreeLLMAPI (no Claude) | Diff review (1 KB) | 1 | 1/1 | n/a (free models) | 7 s | 0/1 |
| 2.1 | … + plugin, Ollama first | Log root cause (300 KB) | 1 | 0/1 | n/a (free models) | 23 s | 1/1 |
| 2.1 | … + plugin, Ollama first | Test file as reply | 1 | 0/1 | n/a (free models) | 235 s | 1/1 |
| 2.1 | … + plugin, Ollama first | Design doc summary (148 KB) | 1 | 0/1 | n/a (free models) | 26 s | 1/1 |
| 2.1 | … + plugin, Ollama first | Diff review (1 KB) | 1 | 1/1 | n/a (free models) | 24 s | 0/1 |
| 2.1 | … + plugin, FreeLLMAPI only | Log root cause (300 KB) | 1 | 0/1 | n/a (free models) | 54 s | 0/1 |
| 2.1 | … + plugin, FreeLLMAPI only | Test file as reply | 1 | 0/1 | n/a (free models) | 900 s | 0/1 |
| 2.1 | … + plugin, FreeLLMAPI only | Design doc summary (148 KB) | 1 | 1/1 | n/a (free models) | 11 s | 0/1 |
| 2.1 | … + plugin, FreeLLMAPI only | Diff review (1 KB) | 1 | 1/1 | n/a (free models) | 7 s | 0/1 |
| 2.2 | Claude alone | Log root cause (300 KB) | 1 | 1/1 | $0.196 | 24 s | 0/1 |
| 2.2 | Claude alone | Test file as reply | 1 | 1/1 | $0.186 | 46 s | 0/1 |
| 2.2 | Claude alone | Design doc summary (148 KB) | 1 | 1/1 | $0.299 | 17 s | 0/1 |
| 2.2 | Claude alone | Diff review (1 KB) | 1 | 1/1 | $0.079 | 10 s | 0/1 |
| 2.2 | Claude + Ollama, then FreeLLMAPI | Log root cause (300 KB) | 2 | 2/2 | $0.116 | 80 s | 2/2 |
| 2.2 | Claude + Ollama, then FreeLLMAPI | Test file as reply | 2 | 2/2 | $0.139 | 38 s | 0/2 |
| 2.2 | Claude + Ollama, then FreeLLMAPI | Design doc summary (148 KB) | 2 | 2/2 | $0.073 | 38 s | 2/2 |
| 2.2 | Claude + Ollama, then FreeLLMAPI | Diff review (1 KB) | 2 | 2/2 | $0.029 | 10 s | 0/2 |
| 2.2 | Claude + FreeLLMAPI only | Log root cause (300 KB) | 2 | 2/2 | $0.149 | 42 s | 2/2 |
| 2.2 | Claude + FreeLLMAPI only | Test file as reply | 2 | 2/2 | $0.153 | 43 s | 0/2 |
| 2.2 | Claude + FreeLLMAPI only | Design doc summary (148 KB) | 2 | 2/2 | $0.103 | 49 s | 2/2 |
| 2.2 | Claude + FreeLLMAPI only | Diff review (1 KB) | 2 | 2/2 | $0.057 | 10 s | 0/2 |
| 2.2 | … + plugin, Ollama first | Log root cause (300 KB) | 1 | 0/1 | n/a (free models) | 78 s | 0/1 |
| 2.2 | … + plugin, Ollama first | Test file as reply | 1 | 0/1 | n/a (free models) | 163 s | 0/1 |
| 2.2 | … + plugin, Ollama first | Design doc summary (148 KB) | 1 | 0/1 | n/a (free models) | 32 s | 0/1 |
| 2.2 | … + plugin, Ollama first | Diff review (1 KB) | 1 | 1/1 | n/a (free models) | 9 s | 0/1 |
| 2.2 | … + plugin, FreeLLMAPI only | Log root cause (300 KB) | 1 | 0/1 | n/a (free models) | 900 s | 0/1 |
| 2.2 | … + plugin, FreeLLMAPI only | Test file as reply | 1 | 0/1 | n/a (free models) | 122 s | 0/1 |
| 2.2 | … + plugin, FreeLLMAPI only | Design doc summary (148 KB) | 1 | 1/1 | n/a (free models) | 23 s | 0/1 |
| 2.2 | … + plugin, FreeLLMAPI only | Diff review (1 KB) | 1 | 1/1 | n/a (free models) | 9 s | 0/1 |
| 2.4 | Claude alone | Test file written to disk | 2 | 2/2 | $0.188 | 32 s | 0/2 |
| 2.4 | Claude + Ollama, then FreeLLMAPI | Log root cause (300 KB) | 2 | 2/2 | $0.100 | 47 s | 2/2 |
| 2.4 | Claude + Ollama, then FreeLLMAPI | Test file written to disk | 2 | 2/2 | $0.141 | 54 s | 1/2 |
| 2.4 | Claude + Ollama, then FreeLLMAPI | Design doc summary (148 KB) | 2 | 2/2 | $0.062 | 92 s | 2/2 |
| 2.4 | Claude + FreeLLMAPI only | Log root cause (300 KB) | 2 | 2/2 | $0.097 | 23 s | 2/2 |
| 2.4 | Claude + FreeLLMAPI only | Test file written to disk | 2 | 2/2 | $0.159 | 31 s | 0/2 |
| 2.4 | Claude + FreeLLMAPI only | Design doc summary (148 KB) | 2 | 2/2 | $0.094 | 104 s | 2/2 |
