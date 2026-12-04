# Harness

A from-scratch, minimal-to-production **AI Coding Agent Harness** built in Python.  
The goal of this project is to understand and engineer every layer of a modern coding agent (like Claude Code, Codex CLI, or Antigravity) from first principles—starting from a raw stateless tool-calling loop and evolving into a sandboxed, context-aware, observable, multi-agent runtime.

---

## 1. Quickstart (Current Setup)

**Requirements:** Python `>= 3.12`, [`uv`](https://docs.astral.sh/uv/), and local [Ollama](https://ollama.com/) with `qwen2.5:3b` pulled.

```bash
# 1. Start Ollama (recommended: set a wider context window than the 4k default)
OLLAMA_CONTEXT_LENGTH=8192 ollama serve

# 2. Start the interactive REPL
uv run cli.py

# 3. Run the evaluation suite
uv run evals.py
```

---

## 2. Current Scenario Analysis

Everything currently lives in a single file: [`main.py`](main.py) (~493 lines), using the `openai` SDK pointed at Ollama's OpenAI-compatible Chat Completions endpoint (`http://localhost:11434/v1`, model `qwen2.5:3b`).

### What Is Implemented Today (Phase 0 Baseline)
- **Stateless Agent Loop (`run_agent`)**: Bounded `MAX_STEPS = 15` loop sending `messages[]` + `TOOLS` JSON schemas, preserving `assistant` `tool_calls`, executing tools locally, and appending `role: "tool"` observations back into `messages[]`.
- **Workspace Path Sandboxing (`_resolve_workspace_path`)**: Resolves paths against `WORKSPACE_ROOT`, blocks `../` and symlink escapes via `is_relative_to`, blocks `.env` access in file tools, and skips noisy directories (`.git`, `.venv`, `__pycache__`, `node_modules`).
- **Six Core Tools**:
  - `read_file(path)` — UTF-8 file reader.
  - `write_file(path, content)` — Creates parent directories and overwrites UTF-8 files.
  - `edit_file(path, old_text, new_text)` — Strict single-occurrence search-and-replace (refuses ambiguous `>1` matches).
  - `glob(pattern, path)` — Workspace file discovery capped at `200` results.
  - `grep(pattern, path, glob_filter)` — Regex search returning `path:line:text`, capped at `100` matches.
  - `run_shell(command, timeout)` — Subprocess execution isolated in a POSIX session (`start_new_session=True`) with escalated process-group teardown (`SIGTERM` $\to$ 2s grace $\to$ `SIGKILL`), output truncation (`10,000` chars), and structured JSON (`exit_code`, `timed_out`, `stdout`, `stderr`).
- **Safe Dispatch (`run_tool`)**: Validates tool existence, JSON decoding, and argument types, returning errors as strings so the model can self-correct instead of crashing the loop.

### Critical Gaps & What Is Left Out

| Area | Current State | Why It Matters / Failure Mode |
| :--- | :--- | :--- |
| **Context & Token Budgeting** | `read_file` dumps entire files without line numbers; no history compaction. | Because Chat Completions is stateless, every step re-sends the entire `messages[]` array ($O(N^2)$ token growth). Reading a 500-line file (~4k tokens) overflows cloud TPM limits (`413`/`429` on Groq) and silently truncates system prompts/tool schemas under Ollama's default `num_ctx`. |
| **Security & Permissions** | `run_shell` executes any command with full host user permissions (`shell=True`). | File tools block `.env` and `../`, but `run_shell("cat .env")` or `run_shell("rm -rf ...")` bypasses Python path checks completely. No human approval gate or OS sandbox exists. |
| **Codebase Structure** | Monolithic 493-line `main.py` hardcoded to Ollama `qwen2.5:3b`. | Hard to swap providers (Ollama, Groq, Anthropic, OpenAI), unit-test components in isolation, or extend tools cleanly. |
| **UX & Session State** | One-shot CLI (`sys.argv` / single `input()`); no streaming. | User sees no output while the model generates; no multi-turn REPL, no session persistence/resume, and no project instructions loader (`AGENTS.md`). |
| **Reliability & Verification** | No retries, no git checkpoints, no automated tests. | A bad `edit_file` or `write_file` cannot be rolled back automatically; no test suite or eval benchmark exists to measure whether prompt/tool changes actually improve success rate. |
| **Advanced Harness Features** | Single agent loop, flat tool list. | No sub-agents for isolating noisy exploration, no AST/symbol indexing, and no MCP (Model Context Protocol) support. |

---

## 3. Sequence-Wise Roadmap to a Complete Harness

The build order matters: **context control and safety come before UX and multi-agent complexity**, because an agent that overflows its context or runs unguarded shell commands cannot be trusted in longer workflows.

```text
Phase 1: Context & Token Hygiene     (Stop context overflow & blind edits)
   │
   ▼
Phase 2: Safety & Permission Layer   (Gate destructive actions & sandbox shell)
   │
   ▼
Phase 3: Modular Architecture        (Decouple providers, tools, loop, and CLI)
   │
   ▼
Phase 4: Interactive UX & Memory     (Streaming, multi-turn REPL, AGENTS.md, git)
   │
   ▼
Phase 5: Observability & Evals       (Traces, cost/latency metrics, pytest + evals)
   │
   ▼
Phase 6: Advanced Capabilities       (Sub-agents, MCP, AST repo-map, parallel tools)
```

---

## 4. Detailed Sequence-Wise TODO Plan

### Phase 1 — Context & Token Hygiene (Immediate Priority)
*Goal: Keep prompts accurate, minimal, and bounded regardless of repository size or step count.*

- [ ] **Paginated, line-numbered `read_file`**
  - Add `start_line` (default `1`) and `end_line` parameters to `read_file` and its JSON Schema.
  - Format output with `1: <line>` prefixes and cap each read (e.g., `120` lines / `5,000` chars) with a footer telling the model how to request the next slice.
- [ ] **Context compaction & stale tool-output eviction**
  - Deduplicate identical repeated read-only tool calls (`read_file`, `glob`, `grep`) so only the latest result remains in `messages[]`.
  - Add token/char budget tracking: replace older `role: "tool"` payloads with short tombstones while preserving `tool_call_id` pairing invariants.
  - Add optional LLM-driven conversation summarization when total history crosses a high-water mark (e.g., 70% of `num_ctx`).
- [ ] **Smart truncation & `.gitignore` awareness**
  - Update `_truncate_output` to preserve head + tail (where stack traces live) for `run_shell` and `grep`.
  - Respect `.gitignore` patterns in `glob` and `grep` so build artifacts (`dist/`, `target/`, `build/`) don't pollute search results.

---

### Phase 2 — Safety, Approvals & OS Sandboxing
*Goal: Ensure the agent cannot silently destroy files, leak secrets, or run hazardous commands.*

- [ ] **Human-in-the-Loop (HITL) approval policy**
  - Classify tools by risk tier: `read` (`read_file`, `glob`, `grep`), `write` (`write_file`, `edit_file`), and `exec` (`run_shell`).
  - Prompt `[y/N/always]` in the terminal before running `exec` (and optionally `write`) tools, with a `--yes` / auto-approve flag for trusted sandboxed runs.
- [ ] **Command classification & guardrails for `run_shell`**
  - Maintain a denylist / high-risk detector (e.g., `rm -rf`, `sudo`, `curl | sh`, `git push --force`, reading `.env`/SSH keys).
  - Strip sensitive environment variables (e.g., `GROQ_API_KEY`, `OPENAI_API_KEY`) from the child environment passed to `subprocess.Popen(..., env=sanitized_env)`.
- [ ] **OS-level sandboxing**
  - Wrap `run_shell` execution in a platform sandbox (`sandbox-exec` / Seatbelt profile on macOS, `bubblewrap` / namespaces or Docker container on Linux) restricting writes to `WORKSPACE_ROOT` and optionally disabling network access.
- [ ] **Pre-edit snapshots / Git safety**
  - Record file state (or create lightweight git stash/shadow commits) before mutations so users can run `/undo` or `git diff` cleanly after an agent run.

---

### Phase 3 — Modular Architecture & Provider Abstraction
*Goal: Break the 493-line monolith into clean, testable modules and support any LLM backend.*

- [ ] **Refactor into a Python package (`src/harness/`)**
  - `providers/` — Unified interface (`ModelProvider.complete(...)` / `.stream(...)`) with adapters for Ollama, Groq, OpenAI, and Anthropic (native `tool_use` / `tool_result` blocks).
  - `tools/` — Self-registering `@tool` decorator that auto-generates JSON Schemas from Python type hints and docstrings (eliminating drift between function signatures and `TOOLS`).
  - `loop.py` — Pure agent state machine decoupled from `print()`/`input()` I/O via event callbacks (`OnTextDelta`, `OnToolCall`, `OnToolResult`, `OnApprovalRequest`).
  - `config.py` — Runtime configuration via CLI flags, `.env`, and project config (`harness.toml`).
- [ ] **Resilient provider transport**
  - Configurable retries with exponential backoff + `Retry-After` handling for `429` rate limits and transient `5xx` errors.
  - Explicit `APIConnectionError` diagnostics and configurable `max_completion_tokens` / `temperature` / `num_ctx`.
- [ ] **Remove unused dependencies or align `pyproject.toml`**
  - Clean up dependencies (e.g., either use `httpx` directly for a raw HTTP client, or keep `openai` + add `pytest` in `[dependency-groups]` dev).

---

### Phase 4 — Interactive UX, Memory & Developer Workflow
*Goal: Turn the one-shot script into a pleasant, stateful CLI coding assistant.*

- [ ] **Token & tool-call streaming**
  - Stream assistant tokens (`stream=True`) in real time while assembling partial `tool_calls` JSON deltas cleanly.
- [ ] **Multi-turn REPL & slash commands**
  - Persistent interactive loop maintaining conversation state across user prompts.
  - Built-in slash commands: `/help`, `/clear`, `/compact`, `/model <name>`, `/diff`, `/undo`, `/exit`.
- [ ] **Session persistence & resume**
  - Save conversation trajectories to `.harness/sessions/<id>.json` (or SQLite) so sessions can be listed and resumed (`uv run main.py --resume <id>`).
- [ ] **Project instruction & memory injection**
  - Automatically discover and inject `AGENTS.md` / `HARNESS.md` (and git branch/status summary) into the system prompt at session start.
- [ ] **Multi-file editing & verification tools**
  - Add `git_status`, `git_diff`, and a `patch` / multi-hunk `edit_file` mode to reduce round-trips on multi-line refactors.
  - Optional background process manager (`start_background`, `read_logs`, `stop_process`) for dev servers and watchers.

---

### Phase 5 — Observability, Testing & Evaluation Harness
*Goal: Measure reliability scientifically instead of guessing.*

- [ ] **Structured trajectory logging**
  - Emit per-run JSONL traces (`.harness/logs/<run_id>.jsonl`) capturing prompt, model, step number, tool arguments, tool latency, token counts (`prompt_tokens`, `completion_tokens`), and finish reason.
- [ ] **Unit & integration test suite (`pytest`)**
  - Deterministic tests for every tool (`_resolve_workspace_path` symlink escapes, `edit_file` ambiguity, `run_shell` orphan process-group cleanup, compaction invariants).
  - Mocked provider tests verifying multi-step tool loops, malformed JSON recovery, and retry logic.
- [ ] **Automated agent eval benchmark**
  - Build a small suite of 10–20 reproducible coding tasks (fix a bug, add a test, refactor a function, run `pytest` to verify) in temporary git worktrees.
  - Compare models (`qwen2.5:3b` vs `qwen3-vl:4b` vs `llama3.2:3b` vs cloud models) on **pass rate, average steps, wall-clock time, and total tokens**.

---

### Phase 6 — Advanced Agent Capabilities
*Goal: Handle large repositories, external integrations, and long-horizon tasks.*

- [ ] **Sub-agent delegation (`invoke_subagent`)**
  - Spawn isolated child loops (with read-only tools and their own fresh `messages[]`) for broad codebase exploration so noisy search history never pollutes the main editor's context.
- [ ] **Parallel tool execution**
  - When a model emits multiple independent read-only `tool_calls` in one turn, execute them concurrently (`ThreadPoolExecutor` / `asyncio.gather`) while keeping `messages[]` ordering deterministic.
- [ ] **AST / Repo-Map indexing**
  - Use `tree-sitter` (or Python's `ast` module) to generate a compact symbol map (classes, functions, signatures) injected upfront so the agent navigates large repos in fewer `glob`/`grep` turns.
- [ ] **MCP (Model Context Protocol) client**
  - Connect external MCP servers (stdio / SSE) to dynamically discover and register third-party tools (databases, docs, browser, GitHub) into `TOOL_REGISTRY`.
- [ ] **Planning & self-verification loop**
  - Optional Plan-then-Execute mode (`read` + `grep` $\to$ user-approved plan $\to$ `edit` $\to$ `run_shell` test verification before final answer).
