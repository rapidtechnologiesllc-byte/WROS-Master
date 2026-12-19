"""Gate 53b: reuse before rewrite, by logic (#803).

Gate 53 (.githooks/pre-commit) blocks a new backend function whose NAME repeats one in another module.
This check blocks new backend code whose BODY repeats existing code under any name.

For each function added in the staged change under backend/app, its statements are normalised: names,
arguments, attributes and constants are erased and the structure kept. A run of MIN_RUN consecutive
normalised statements that also appears in an existing backend/app function makes the new function a
redundant copy. The fix is to call the existing function.

Escape: "# reuse-ok: <reason>" on the def line. A bare "# reuse-ok" is refused.

Usage (from the repo root, as the gate runs it): python backend/scripts/reuse_check.py
Exit 0 when clean, 1 with one line per problem.
"""
import ast
import copy
import glob
import re
import subprocess
import sys
from typing import Dict, Iterable, List, Optional, Tuple

MIN_RUN = 4
APP_GLOB = "backend/app/**/*.py"
ESCAPE = "# reuse-ok"
ESCAPE_WITH_REASON = re.compile(r"#\s*reuse-ok\s*:\s*\S")


class _Erase(ast.NodeTransformer):
    """Erase every name, argument, attribute and constant value; keep the structure."""

    def visit_Name(self, node):
        node.id = "_"
        return node

    def visit_arg(self, node):
        node.arg = "_"
        return node

    def visit_Attribute(self, node):
        self.generic_visit(node)
        node.attr = "_"
        return node

    def visit_Constant(self, node):
        node.value = type(node.value).__name__
        return node


def normalised_statements(func: ast.AST) -> List[str]:
    """The function body as a list of erased statement dumps."""
    statements = []
    for stmt in func.body:
        erased = _Erase().visit(copy.deepcopy(stmt))
        statements.append(ast.dump(erased))
    return statements


def runs(statements: List[str], size: int = MIN_RUN) -> Iterable[Tuple[str, ...]]:
    for i in range(len(statements) - size + 1):
        yield tuple(statements[i:i + size])


def functions_of(source: str) -> List[Tuple[int, int, List[str]]]:
    """(start line, end line, normalised statements) for every function in a module."""
    tree = ast.parse(source)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append((node.lineno, node.end_lineno, normalised_statements(node)))
    return found


def existing_runs(sources: Dict[str, str]) -> Dict[Tuple[str, ...], set]:
    """Every run of MIN_RUN statements in the existing functions -> the set of (file, def line) it is in."""
    index: Dict[Tuple[str, ...], set] = {}
    for path, source in sources.items():
        try:
            functions = functions_of(source)
        except SyntaxError:
            continue
        for start, _, statements in functions:
            for run in runs(statements):
                index.setdefault(run, set()).add((path, start))
    return index


def redundant_in(new_source: str, path: str, existing: Dict[Tuple[str, ...], set],
                 only_lines: Optional[List[Tuple[int, int]]] = None) -> List[str]:
    """Messages for new functions whose body repeats an existing run. A function is never compared with
    itself. only_lines restricts the check to functions whose def line was added (None: every function)."""
    problems = []
    for start, end, statements in functions_of(new_source):
        if len(statements) < MIN_RUN:
            continue
        if only_lines is not None and not any(lo <= start <= hi for lo, hi in only_lines):
            continue
        for run in runs(statements):
            copies = existing.get(run, set()) - {(path, start)}
            if copies:
                where_path, where_line = sorted(copies)[0]
                problems.append(f"line {start} repeats logic already at {where_path}:{where_line}")
                break
    return problems


def reuse_ok_problem(def_line: str) -> Optional[str]:
    """A bare '# reuse-ok' is refused; '# reuse-ok: <reason>' is accepted."""
    if ESCAPE not in def_line:
        return None
    if ESCAPE_WITH_REASON.search(def_line):
        return None
    return "'# reuse-ok' needs a reason: '# reuse-ok: <why this copy is needed>'"


def added_lines(diff: str) -> Dict[str, List[Tuple[int, int]]]:
    """path -> the added line ranges in the new file, from a `git diff -U0` text."""
    ranges: Dict[str, List[Tuple[int, int]]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:]
        elif line.startswith("@@") and path:
            match = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2)) if match.group(2) is not None else 1
                if count:
                    ranges.setdefault(path, []).append((start, start + count - 1))
    return ranges


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False).stdout


def main() -> int:
    staged = added_lines(_git("diff", "--cached", "-U0", "--", "backend/app/*.py"))
    if not staged:
        return 0
    sources = {}
    for path in glob.glob(APP_GLOB, recursive=True):
        with open(path, encoding="utf-8") as handle:
            sources[path.replace("\\", "/")] = handle.read()

    index = existing_runs(sources)
    problems = []
    for path, ranges in staged.items():
        try:
            with open(path, encoding="utf-8") as handle:
                new_source = handle.read()
        except OSError:
            continue
        lines = new_source.splitlines()
        for start, _, _ in functions_of(new_source):
            problem = reuse_ok_problem(lines[start - 1]) if start - 1 < len(lines) else None
            if problem:
                problems.append(f"{path}:{start} {problem}")
        for message in redundant_in(new_source, path, index, ranges):
            problems.append(f"{path}: {message}")

    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
