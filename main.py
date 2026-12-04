import hashlib
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from openai import OpenAI

WORKSPACE_ROOT = Path(__file__).resolve().parent
MAX_STEPS = 15
IGNORED_DIRS = {".git", ".venv", "__pycache__", "node_modules"}
MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 100
MAX_SHELL_OUTPUT_CHARS = 10_000
DEFAULT_SHELL_TIMEOUT = 30
MAX_SHELL_TIMEOUT = 120
MODEL_NAME = "qwen2.5:3b"
SYSTEM_PROMPT = (
    "You are a concise coding assistant operating inside a local workspace.\n"
    "Rules:\n"
    "1. Always inspect files with read_file, glob, or grep before answering or editing.\n"
    "2. Use read_file with start_line/end_line for targeted sections instead of reading whole large files.\n"
    "3. Prefer edit_file for targeted changes; only use write_file for new files or full rewrites.\n"
    "4. Verify code changes with run_shell when appropriate, and never invent file contents or tool outputs."
)

class FileCache:
    def __init__(self) -> None:
        self._seen: dict[tuple[str, int, int | None], tuple[str, int]] = {}

    def check_or_store(
        self, path: str, start: int, end: int | None, text: str, step: int
    ) -> str | None:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        key = (path, start, end)

        prev = self._seen.get(key)
        if prev is not None and prev[0] == digest:
            return f"[Skipped duplicate read of '{path}' ({start}-{end}); unchanged since step {prev[1]}]"

        self._seen[key] = (digest, step)
        return None

    def invalidate(self, path: str) -> None:
        for k in [k for k in self._seen if k[0] == path]:
            del self._seen[k]
    





def load_env(path: Path = WORKSPACE_ROOT / ".env") -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _resolve_workspace_path(path: str, *, allow_env: bool = False) -> tuple[Path | None, str | None]:
    """Resolve a relative path and enforce workspace sandboxing."""
    try:
        target = (WORKSPACE_ROOT / path).resolve()
    except OSError as exc:
        return None, f"Error: invalid path '{path}': {exc}"
    if not target.is_relative_to(WORKSPACE_ROOT):
        return None, f"Error: path escapes workspace: {path}"
    if not allow_env and target.name == ".env":
        return None, "Error: access to .env is restricted"
    return target, None


def _is_ignored(path: Path) -> bool:
    """Skip noisy or sensitive directories when walking the workspace."""
    rel_parts = path.relative_to(WORKSPACE_ROOT).parts
    return any(part in IGNORED_DIRS for part in rel_parts) or path.name == ".env"


def read_file(path: str, start_line: int | None = 1, end_line: int | None = None) -> str:
    """Read a line-numbered slice (up to 100 lines) of a UTF-8 file inside the workspace."""
    if start_line is None:
        start_line = 1
    if isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1:
        return "Error: start_line must be an integer >= 1"
    if end_line is not None and (
        isinstance(end_line, bool) or not isinstance(end_line, int) or end_line < start_line
    ):
        return "Error: end_line must be an integer >= start_line"

    target, err = _resolve_workspace_path(path)
    if err:
        return err
    assert target is not None
    if not target.is_file():
        return f"Error: file not found: {path}"
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return f"Error: file is not valid UTF-8 text: {path}"
    except OSError as exc:
        return f"Error: could not read '{path}': {exc}"

    total = len(lines)
    if total == 0:
        return f"{path} is empty (0 lines)."
    if start_line > total:
        return f"Error: start_line {start_line} exceeds file length ({total} lines)"

    end = min(total, end_line if end_line is not None else start_line + 99, start_line + 99)
    numbered = [f"{i}: {lines[i - 1]}" for i in range(start_line, end + 1)]
    if end < total:
        numbered.append(f"... ({total - end} more lines; call read_file with start_line={end + 1})")
    return "\n".join(numbered)


def write_file(path: str, content: str) -> str:
    """Create or overwrite a UTF-8 text file inside the workspace root."""
    target, err = _resolve_workspace_path(path)
    if err:
        return err
    assert target is not None
    if target.is_dir():
        return f"Error: path is a directory: {path}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        chars_written = target.write_text(content, encoding="utf-8")
        return f"Wrote {chars_written} characters to {path}"
    except (OSError, UnicodeEncodeError) as exc:
        return f"Error: could not write '{path}': {exc}"


def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Strict search-and-replace: requires old_text to match exactly once."""
    if not old_text:
        return "Error: old_text must not be empty"
    target, err = _resolve_workspace_path(path)
    if err:
        return err
    assert target is not None
    if not target.is_file():
        return f"Error: file not found: {path}"
    try:
        content = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"Error: could not read '{path}': {exc}"

    occurrences = content.count(old_text)
    if occurrences == 0:
        return f"Error: old_text not found in {path}"
    if occurrences > 1:
        return (
            f"Error: old_text matched {occurrences} times in {path}; "
            "provide more surrounding context so the match is unique"
        )

    updated = content.replace(old_text, new_text, 1)
    try:
        target.write_text(updated, encoding="utf-8")
        return f"Edited {path} (replaced 1 occurrence)"
    except (OSError, UnicodeEncodeError) as exc:
        return f"Error: could not write '{path}': {exc}"


def glob(pattern: str, path: str = ".") -> str:
    """Find workspace files matching a glob pattern (e.g. '**/*.py')."""
    base, err = _resolve_workspace_path(path, allow_env=True)
    if err:
        return err
    assert base is not None
    if not base.is_dir():
        return f"Error: directory not found: {path}"

    matches: list[str] = []
    truncated = False
    for candidate in sorted(base.glob(pattern)):
        resolved = candidate.resolve()
        if not resolved.is_relative_to(WORKSPACE_ROOT):
            continue
        if _is_ignored(resolved):
            continue
        matches.append(str(resolved.relative_to(WORKSPACE_ROOT)))
        if len(matches) >= MAX_GLOB_RESULTS:
            truncated = True
            break

    if not matches:
        return f"No files matched '{pattern}' under '{path}'"
    output = "\n".join(matches)
    if truncated:
        output += f"\n... (truncated at {MAX_GLOB_RESULTS} results)"
    return output


def grep(pattern: str, path: str = ".", glob_filter: str | None = None) -> str:
    """Search UTF-8 files for a regex pattern, returning path:line:text."""
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"Error: invalid regex '{pattern}': {exc}"

    target, err = _resolve_workspace_path(path, allow_env=True)
    if err:
        return err
    assert target is not None
    if not target.exists():
        return f"Error: path not found: {path}"

    if target.is_file():
        files = [target]
    else:
        files = sorted(p for p in target.rglob("*") if p.is_file())

    results: list[str] = []
    truncated = False
    for file_path in files:
        resolved = file_path.resolve()
        if not resolved.is_relative_to(WORKSPACE_ROOT) or _is_ignored(resolved):
            continue
        rel = str(resolved.relative_to(WORKSPACE_ROOT))
        if glob_filter and not (
            fnmatch.fnmatch(rel, glob_filter) or fnmatch.fnmatch(resolved.name, glob_filter)
        ):
            continue
        try:
            lines = resolved.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue

        for line_no, line in enumerate(lines, start=1):
            if regex.search(line):
                snippet = line if len(line) <= 300 else line[:300] + "..."
                results.append(f"{rel}:{line_no}:{snippet}")
                if len(results) >= MAX_GREP_MATCHES:
                    truncated = True
                    break
        if truncated:
            break

    if not results:
        return f"No matches found for /{pattern}/ under '{path}'"
    output = "\n".join(results)
    if truncated:
        output += f"\n... (truncated at {MAX_GREP_MATCHES} matches)"
    return output


def _truncate_output(text: str, limit: int = MAX_SHELL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    omitted = len(text) - limit
    return f"{text[:half]}\n... [{omitted} chars omitted] ...\n{text[-half:]}"


def run_shell(command: str, timeout: int = DEFAULT_SHELL_TIMEOUT) -> str:
    """Execute a shell command in the workspace with process-group timeout cleanup."""
    if not command.strip():
        return "Error: command must not be empty"
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or timeout < 1
        or timeout > MAX_SHELL_TIMEOUT
    ):
        return f"Error: timeout must be an integer between 1 and {MAX_SHELL_TIMEOUT} seconds"

    # Ensure the active Python venv bin dir is on PATH so `python` works inside run_shell.
    env = os.environ.copy()
    venv_bin = str(Path(sys.executable).parent)
    env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"

    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=WORKSPACE_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,  # Isolate child + descendants in a new process group.
    )

    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        # Terminate the entire process group so backgrounded/child processes don't orphan.
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            stdout, stderr = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
        except ProcessLookupError:
            stdout, stderr = proc.communicate()

    return json.dumps(
        {
            "exit_code": proc.returncode,
            "timed_out": timed_out,
            "stdout": _truncate_output(stdout),
            "stderr": _truncate_output(stderr),
        },
        indent=2,
    )


# JSON Schema sent to the model so it knows how to invoke each tool.
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read up to 100 line-numbered lines of a file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the file (e.g. 'main.py').",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "1-based start line (default 1).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Optional inclusive 1-based end line.",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the file (e.g. 'notes.txt').",
                    },
                    "content": {
                        "type": "string",
                        "description": "Full UTF-8 text content to write to the file.",
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Edit an existing file using strict search-and-replace. "
                "old_text must match exactly once in the file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path to the file to edit.",
                    },
                    "old_text": {
                        "type": "string",
                        "description": "Exact existing text to replace (must occur once).",
                    },
                    "new_text": {
                        "type": "string",
                        "description": "Replacement text.",
                    },
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "glob",
            "description": "Find files in the workspace matching a glob pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern (e.g. '**/*.py', '*.toml').",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional base directory relative to workspace root (default '.').",
                    },
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search workspace files for a regular expression pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Python regular expression pattern to search for.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional relative file or directory to search (default '.').",
                    },
                    "glob_filter": {
                        "type": "string",
                        "description": "Optional filename/path glob filter (e.g. '*.py').",
                    },
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": (
                "Run a shell command in the workspace root with a timeout and return "
                "JSON containing exit_code, timed_out, stdout, and stderr."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Shell command to execute.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": f"Timeout in seconds (1-{MAX_SHELL_TIMEOUT}, default {DEFAULT_SHELL_TIMEOUT}).",
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    },
]

# Dispatch table mapping tool names to local Python callables.
TOOL_REGISTRY = {
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "glob": glob,
    "grep": grep,
    "run_shell": run_shell,
}


def run_tool(name: str, raw_arguments: str) -> str:
    """Parse JSON arguments and invoke a registered tool safely."""
    fn = TOOL_REGISTRY.get(name)
    if fn is None:
        return f"Error: unknown tool '{name}'"
    try:
        args = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"Error: invalid JSON arguments: {exc}"
    if not isinstance(args, dict):
        return "Error: tool arguments must decode to a JSON object"
    try:
        return str(fn(**args))
    except TypeError as exc:
        return f"Error: invalid arguments for '{name}': {exc}"


def compact_messages(messages: list[dict] , max_chars: int = 12_000) -> list[dict]:
        """Shrink old large tool outputs only when history exceeds max_chars."""

        copy = [dict(m) for m in messages]
        total = sum(len(str(m.get("content") or "")) for m in copy)

        if total <= max_chars:
            return copy
        

        # Never mask the tool results from the most recent assistant turn
        last_assistant = max(
            (i for i, m in enumerate(copy) if m.get("role") == "assistant"),
            default=0,
        )

        for i, msg in enumerate(copy):
            if i >= last_assistant:
                break

            content = str(msg.get("content") or "")
            if msg.get("role") == "tool" and len(content) > 300:
                stub = "[earlier tool output compacted]"
                msg["content"] = stub
                total -= len(content) - len(stub)

                if total <= max_chars:
                    break
        return copy



def run_agent_loop(client: OpenAI, messages: list[dict], file_cache: FileCache) -> str:
    """Run tool-calling steps on an existing message list until the model answers."""
    for step in range(1, MAX_STEPS + 1):
        response = client.chat.completions.create(
            model=MODEL_NAME,
            messages=compact_messages(messages),
            tools=TOOLS,
        )

        assistant_msg = response.choices[0].message
        # Preserve the assistant turn (including tool_calls) in conversation history.
        assistant_turn: dict = {"role": "assistant", "content": assistant_msg.content}
        if assistant_msg.tool_calls:
            assistant_turn["tool_calls"] = [
                tc.model_dump(exclude_none=True) for tc in assistant_msg.tool_calls
            ]
        messages.append(assistant_turn)

        if not assistant_msg.tool_calls:
            return assistant_msg.content or ""

        for tool_call in assistant_msg.tool_calls:
            print(f"[step {step}] calling {tool_call.function.name}({tool_call.function.arguments})")
            result = run_tool(tool_call.function.name, tool_call.function.arguments)

            if not result.startswith("Error:"):
                args = json.loads(tool_call.function.arguments or "{}")
                file_path = args.get("path", "")
                if tool_call.function.name == "read_file":
                    stub = file_cache.check_or_store(
                        file_path,
                        args.get("start_line") or 1,
                        args.get("end_line"),
                        result,
                        step,
                    )
                    if stub is not None:
                        result = stub
                elif tool_call.function.name in {"write_file", "edit_file"}:
                    file_cache.invalidate(file_path)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result,
                }
            )

    raise RuntimeError(f"Agent exceeded MAX_STEPS ({MAX_STEPS}) without a final response")


def create_client() -> OpenAI:
    """Load environment variables and initialize the local Ollama OpenAI client."""
    load_env()
    return OpenAI(
        api_key="ollama",
        base_url="http://localhost:11434/v1",
    )
