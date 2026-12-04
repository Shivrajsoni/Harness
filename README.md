# Harness

A from-scratch **AI Coding Agent Harness** built in Python to learn and engineer every layer of a modern coding agent—from a minimal tool-calling loop to a production-grade CLI runtime.

---

## 1. Quickstart

**Requirements:** Python `>= 3.12`, [`uv`](https://docs.astral.sh/uv/), and local [Ollama](https://ollama.com/) with `qwen2.5:3b` pulled.

```bash
# 1. Start Ollama with an 8k+ context window (default is 4096)
OLLAMA_CONTEXT_LENGTH=8192 ollama serve

# 2. Start the interactive coding REPL
uv run cli.py

# 3. Run the evaluation suite (use -v to inspect tool calls)
uv run evals.py
uv run evals.py -v qwen2.5:3b
uv run evals.py qwen2.5:3b qwen3-vl:4b llama3.2:3b
```

---

## 2. Current Architecture (What Exists Today)

The codebase is organized into three focused files:

| File | Role | Key Components |
| :--- | :--- | :--- |
| [`main.py`](main.py) | **Agent Engine & Tools** | `SYSTEM_PROMPT`, `FileCache`, `compact_messages`, `run_agent_loop`, `create_client`, `run_tool`, and 6 tools (`read_file`, `write_file`, `edit_file`, `glob`, `grep`, `run_shell`). |
| [`cli.py`](cli.py) | **Interactive REPL** | `Session` (`messages` + `file_cache`), `run_turn` (with `Ctrl-C` atomic rollback), slash commands (`/help`, `/new`, `/stats`, `/exit`). |
| [`evals.py`](evals.py) | **Model Benchmarks** | 5 isolated `TemporaryDirectory` eval cases (`1_read_line`, `2_grep_locate`, `3_edit_fix_bug`, `4_write_and_run`, `5_ambiguous_edit`) graded on actual disk/execution outcomes. |

### Completed So Far
- [x] **Core tool loop (`run_agent_loop`)**: Bounded `MAX_STEPS = 15` loop handling `tool_calls` $\to$ `role: "tool"` observations.
- [x] **Six core tools**:
  - `read_file(path, start_line, end_line)` — line-numbered reads capped at 100 lines with pagination hints.
  - `write_file(path, content)` — creates parent dirs and writes UTF-8 files.
  - `edit_file(path, old_text, new_text)` — strict single-match search-and-replace (rejects `0` or `>1` matches).
  - `glob(pattern, path)` & `grep(pattern, path, glob_filter)` — capped workspace search skipping `.git`, `.venv`, `__pycache__`, `node_modules`, and `.env`.
  - `run_shell(command, timeout)` — POSIX session isolation (`start_new_session=True`), `SIGTERM` $\to$ `SIGKILL` process-group timeout cleanup, `.venv` `PATH` injection, and head+tail output truncation.
- [x] **Context hygiene v1**: `FileCache` (skips duplicate unchanged `(path, start, end)` reads, invalidates on write/edit) + `compact_messages` (masks stale tool outputs past `12_000` chars while preserving `tool_call_id` pairing).
- [x] **Interactive REPL v1**: Multi-turn `Session` in [`cli.py`](cli.py) with clean `Ctrl-C` turn cancellation.
- [x] **Starter evals**: Reproducible local benchmark in [`evals.py`](evals.py) (`qwen2.5:3b` currently scores `3/5` baseline).

### What Is Still Missing
- **UI/UX**: No token streaming (`stream=True`), no color/diff previews, no input history/multiline editing, no session save/resume.
- **Security**: `run_shell` runs with full host user privileges and no confirmation prompt; `.env` is blocked in Python file tools, not in shell commands.
- **Tools**: No git inspection (`git_status`, `git_diff`), no directory tree (`list_dir`), no `delete_file`/`move_file`, no multi-hunk patching, no background processes.
- **Production Structure & Reliability**: Still hardcoded to local Ollama; no `429`/retry backoff, no `AGENTS.md` project memory, no JSONL trace logs, and no `pytest` unit test suite.

---

## 3. Sequence-Wise Roadmap to a Production Harness

Build in this order: **UX visibility $\to$ security boundaries $\to$ richer tools $\to$ modular architecture $\to$ observability/tests $\to$ scale**.

---

### Step 1 — Interactive UI/UX & Streaming (Next Target)
*Goal: Make the terminal feel responsive, readable, and forgiving.*

- **How to approach it:**
  1. **Decouple engine output from `print()`**: Pass callbacks (e.g., `on_text_delta`, `on_tool_call`, `on_tool_result`) into `run_agent_loop` so [`main.py`](main.py) stays UI-agnostic.
  2. **Stream tokens & reassemble `tool_calls`**: Use `stream=True` and accumulate partial `delta.tool_calls` by `tc.index` before executing `run_tool`.
  3. **Upgrade terminal readability**: Use ANSI colors (or `rich` / `prompt_toolkit`) to show live spinners while waiting, syntax-highlighted diffs on `edit_file`, and arrow-key command history.
- **TODOs:**
  - [ ] Add `stream=True` token streaming + fragmented `tool_calls` assembler.
  - [ ] Add colored output, unified diff preview for `edit_file`/`write_file`, and a waiting spinner.
  - [ ] Add `/model <name>`, `/diff`, `/undo`, and `/compact` slash commands in [`cli.py`](cli.py).
  - [ ] Persist sessions to `.harness/sessions/<id>.json` with `--resume`.

---

### Step 2 — Security, Permissions & Sandboxing
*Goal: Prevent accidental file destruction, secret leaks, and unsafe shell commands.*

- **How to approach it:**
  1. **Risk-tier permissions**: Tag every tool as `read` (auto-run), `write` (`write_file`, `edit_file`), or `exec` (`run_shell`). Prompt `[y/N/always]` before `exec` (and optionally `write`), with a `--yes` flag for automated evals.
  2. **Environment & command hygiene**: Strip sensitive keys from `run_shell`'s `env`, flag high-risk patterns (`rm -rf`, `sudo`, `curl | sh`, `git push --force`), and respect `.gitignore` in `glob`/`grep`.
  3. **OS-level isolation & undo**: Run `run_shell` inside macOS `sandbox-exec` (or Docker/Linux namespaces) restricting writes to `WORKSPACE_ROOT`, and snapshot edited files so `/undo` can always revert.
- **TODOs:**
  - [ ] Add tool risk tiers + interactive `[y/N/always]` approval gate before `run_shell` / file writes.
  - [ ] Strip secret env vars (`*_API_KEY`, `*_TOKEN`) from `run_shell` subprocesses.
  - [ ] Add pre-edit file snapshots (or lightweight git backups) to power `/undo`.
  - [ ] Wrap `run_shell` in an OS sandbox (`sandbox-exec` on macOS / container on Linux).

---

### Step 3 — Expanding the Toolbelt
*Goal: Give the agent the right primitives so small models solve tasks in fewer steps.*

- **How to approach it:** Keep schemas crisp and minimal—every extra tool consumes context tokens on every turn. Group related actions cleanly and enforce the same `_resolve_workspace_path` sandbox everywhere.
- **TODOs:**
  - [ ] **Git tools**: `git_status`, `git_diff`, `git_log` (read-only awareness of repo changes).
  - [ ] **Filesystem tools**: `list_dir(path, depth)` (compact tree view), `delete_file`, `move_file`.
  - [ ] **Better editing**: Multi-hunk `edit_file` (or unified `apply_patch`) + clearer error hints when `old_text` matches multiple times (targeting `5_ambiguous_edit`).
  - [ ] **Background processes**: `start_process` / `read_process_logs` / `stop_process` for dev servers and test watchers.
  - [ ] **Web/Docs tool (optional)**: `fetch_url` (HTML-to-markdown, domain/SSRF checks) for reading external docs.

---

### Step 4 — Modular Architecture & Multi-Provider Support
*Goal: Move from 3 scripts to a clean package that works with Ollama, Groq, OpenAI, and Anthropic.*

- **How to approach it:** Define a thin `Provider` interface returning a normalized response (`text`, `tool_calls`, `usage`), auto-generate JSON schemas from Python type hints + docstrings (so code and `TOOLS` never drift), and inject project rules (`AGENTS.md`) at session start.
- **TODOs:**
  - [ ] Reorganize into `src/harness/` (`providers/`, `tools/`, `loop.py`, `session.py`, `cli.py`).
  - [ ] Support multiple backends (`--provider ollama|groq|openai|anthropic`) via env/config.
  - [ ] Add retry/backoff for `429` rate limits and transient `5xx` errors + `max_completion_tokens` caps.
  - [ ] Auto-load `AGENTS.md` (and current git branch/status) into `SYSTEM_PROMPT`.
  - [ ] Add LLM-based summary compaction when `compact_messages` hits a high-water mark (e.g., 75% of `num_ctx`).

---

### Step 5 — Observability, Testing & Stronger Evals
*Goal: Debug failures fast and measure every harness change with numbers.*

- **How to approach it:** Log every turn as structured JSONL (never rely only on terminal prints), maintain a fast deterministic `pytest` suite (0 LLM calls), and expand [`evals.py`](evals.py) to track `Pass@k`, token usage, and failure reasons.
- **TODOs:**
  - [ ] Emit JSONL run traces to `.harness/logs/<run_id>.jsonl` (step, tool, args, duration, token `usage`).
  - [ ] Add `pytest` unit tests for all tools, path-escape checks, `FileCache`, `compact_messages`, and mocked loops.
  - [ ] Upgrade [`evals.py`](evals.py) with `Pass@k` trials, token/latency summaries, and 10–15 multi-file coding tasks.

---

### Step 6 — Advanced Agent Capabilities
*Goal: Handle large codebases and long-horizon tasks reliably.*

- **How to approach it:** Keep the main context clean by delegating noisy exploration to child agents, parallelizing safe reads, and indexing code symbols upfront.
- **TODOs:**
  - [ ] **Sub-agents (`invoke_subagent`)**: Spawn isolated read-only child loops for codebase search so noise stays out of the main session.
  - [ ] **Parallel tool execution**: Run multiple read-only `tool_calls` from a single turn concurrently while preserving deterministic `messages[]` order.
  - [ ] **AST / Repo-Map**: Generate a compact function/class signature index (`ast` / `tree-sitter`) to cut `glob`/`grep` turns.
  - [ ] **MCP client**: Connect external Model Context Protocol servers (stdio/SSE) to dynamically load third-party tools.
