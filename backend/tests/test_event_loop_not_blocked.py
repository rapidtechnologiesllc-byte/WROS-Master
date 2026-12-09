"""#627 (2026-12-09): production fell over at ~30 users. Every request's sign-in check was an `async def` doing
blocking database calls, which freezes the server's event loop, so requests ran one at a time. A FastAPI
dependency or endpoint that blocks on the database must be a plain `def` (it then runs in the thread pool)."""
import ast
import pathlib

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
BLOCKING = (".query(", ".execute(", ".commit(", ".flush(", "requests.")


def _blocking_async(path: pathlib.Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            inner = [n for n in ast.walk(node) if n is not node]
            if any(isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith, ast.AsyncFunctionDef)) for n in inner):
                continue
            if any(b in ast.unparse(node) for b in BLOCKING):
                yield f"{path.relative_to(APP.parent)}:{node.lineno} {node.name}"


def test_auth_and_endpoints_never_block_the_event_loop():
    files = [APP / "core" / "dependencies.py", APP / "core" / "webhook_auth.py", *sorted((APP / "api").rglob("*.py"))]
    offenders = [hit for f in files for hit in _blocking_async(f)]
    assert not offenders, "async def with blocking database work (make it a plain def):\n" + "\n".join(offenders)
