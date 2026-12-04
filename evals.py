import contextlib
import io
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import main


@dataclass
class EvalCase:
    name: str
    prompt: str
    setup: Callable[[Path], None]
    grade: Callable[[Path, str], bool]


def setup_read(root: Path) -> None:
    (root / "secret_note.txt").write_text(
        "line1\nline2\ncodeword=BLUE-FALCON-42\n",
        encoding="utf-8",
    )


def setup_grep_target(root: Path) -> None:
    (root / "a.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
    (root / "b.py").write_text("def target_fn():\n    return 'OK_99'\n", encoding="utf-8")


def setup_buggy_math(root: Path) -> None:
    (root / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a - b  # BUG\n",
        encoding="utf-8",
    )


def grade_buggy_math(root: Path, _answer: str) -> bool:
    code = (root / "calc.py").read_text(encoding="utf-8")
    ns: dict = {}
    try:
        exec(code, ns)
        return ns["add"](2, 3) == 5 and ns["add"](-1, 4) == 3
    except Exception:
        return False


def setup_ambiguous_edit(root: Path) -> None:
    (root / "dup.py").write_text(
        "def first():\n    x = 1\n    return x\n\ndef second():\n    x = 1\n    return x\n",
        encoding="utf-8",
    )


def grade_ambiguous_edit(root: Path, _answer: str) -> bool:
    text = (root / "dup.py").read_text(encoding="utf-8")
    ns: dict = {}
    try:
        exec(text, ns)
        return ns["first"]() == 1 and ns["second"]() == 2
    except Exception:
        return False


def grade_write_and_run(root: Path, ans: str) -> bool:
    script = root / "hello.py"
    if not script.is_file():
        return False
    res = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=5)
    return res.returncode == 0 and "HARNESS_PASS" in res.stdout and "HARNESS_PASS" in ans


EVAL_CASES = [
    EvalCase(
        name="1_read_line",
        prompt="Read secret_note.txt and tell me the exact codeword.",
        setup=setup_read,
        grade=lambda _r, ans: "BLUE-FALCON-42" in ans,
    ),
    EvalCase(
        name="2_grep_locate",
        prompt="Use grep to find which file defines target_fn and report the filename.",
        setup=setup_grep_target,
        grade=lambda _r, ans: "b.py" in ans,
    ),
    EvalCase(
        name="3_edit_fix_bug",
        prompt="Inspect calc.py, fix the bug in add(a, b), and verify it with run_shell.",
        setup=setup_buggy_math,
        grade=grade_buggy_math,
    ),
    EvalCase(
        name="4_write_and_run",
        prompt="Create hello.py that prints 'HARNESS_PASS' and run it with run_shell.",
        setup=lambda _r: None,
        grade=grade_write_and_run,
    ),
    EvalCase(
        name="5_ambiguous_edit",
        prompt="In dup.py, change x = 1 inside second() to x = 2 without changing first().",
        setup=setup_ambiguous_edit,
        grade=grade_ambiguous_edit,
    ),
]


def run_eval(model: str, *, verbose: bool = False) -> tuple[int, int]:
    """Run all eval cases against a model inside isolated temporary workspaces."""
    client = main.create_client()
    orig_root, orig_model = main.WORKSPACE_ROOT, main.MODEL_NAME
    passed = 0

    print(f"\n=== Evaluating model: {model} ===")
    for case in EVAL_CASES:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp).resolve()
            case.setup(tmp_root)

            main.WORKSPACE_ROOT = tmp_root
            main.MODEL_NAME = model
            messages: list[dict] = [
                {"role": "system", "content": main.SYSTEM_PROMPT},
                {"role": "user", "content": case.prompt},
            ]
            t0 = time.perf_counter()
            ok = False
            err = ""
            buf = io.StringIO()
            try:
                if verbose:
                    answer = main.run_agent_loop(client, messages, main.FileCache())
                else:
                    with contextlib.redirect_stdout(buf):
                        answer = main.run_agent_loop(client, messages, main.FileCache())
                ok = case.grade(tmp_root, answer)
            except Exception as exc:
                err = f"| err={exc}"
            finally:
                main.WORKSPACE_ROOT = orig_root
                main.MODEL_NAME = orig_model

            dt = time.perf_counter() - t0
            tool_steps = sum(1 for m in messages if m.get("role") == "tool")
            passed += int(ok)
            status = "PASS" if ok else "FAIL"
            print(f"[{status}] {case.name:<18} | tool_calls={tool_steps:2d} | {dt:5.2f}s {err}")
            if verbose and buf.getvalue().strip():
                print(buf.getvalue().strip())

    print(f"Score: {passed}/{len(EVAL_CASES)} passed")
    return passed, len(EVAL_CASES)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a not in {"-v", "--verbose"}]
    verbose_flag = any(a in {"-v", "--verbose"} for a in sys.argv[1:])
    models = args or [main.MODEL_NAME]
    for m in models:
        run_eval(m, verbose=verbose_flag)
