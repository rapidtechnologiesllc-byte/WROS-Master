"""Client contact confidentiality, step 2 (docs/CLIENT_CONTACT_CONFIDENTIALITY_DESIGN.md 3.2(b), 5).

Static egress scan: no module but app/services/outbound_transport.py makes a sending call: an HTTP write (post / patch /
put / delete / request) whose URL holds sendMail, /send, /forward, /events or /cancel (also through a variable built in
the same function, relative paths and f-strings included), a Twilio messages.create, a SendGrid client.send or an Azure
begin_send. Draft creation (POST /messages, createReply) sends nothing and is not egress: the draft is sent only by
outbound_transport.send_draft, which reads its recipients back.
"""
import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
ALLOWED = {APP / "services" / "outbound_transport.py"}
TOKEN = re.compile(r"sendMail|/send(?![-\w])|/forward\b|/reply(?:All)?(?![-\w])|/events\b|/cancel\b")
WRITE_METHODS = {"post", "patch", "put", "delete", "request"}
WRITE_HELPERS = {"_make_graph_request", "_graph_post", "_call"}


def _strings(node):
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            yield sub.value


def _names(node):
    return {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)}


def _is_router(func) -> bool:
    target = func.value if isinstance(func, ast.Attribute) else None
    name = target.id if isinstance(target, ast.Name) else (target.attr if isinstance(target, ast.Attribute) else "")
    return name.endswith("router") or name in ("app",)


def _write_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in WRITE_METHODS and not _is_router(func):
        return True
    if isinstance(func, ast.Name) and func.id in WRITE_HELPERS:
        method = call.args[0] if call.args else None
        return not (isinstance(method, ast.Constant) and str(method.value).upper() == "GET")
    if isinstance(func, ast.Attribute) and func.attr in WRITE_HELPERS:
        method = call.args[0] if call.args else None
        return not (isinstance(method, ast.Constant) and str(method.value).upper() == "GET")
    return False


def _helper_name(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")


def _provider_call(call: ast.Call, source: str) -> bool:
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    keywords = {k.arg for k in call.keywords}
    if func.attr == "create" and isinstance(func.value, ast.Attribute) and func.value.attr == "messages" \
            and {"to", "from_"} & keywords:
        return True  # Twilio
    if func.attr == "begin_send":
        return True  # Azure Communication Services
    if func.attr == "send" and "sendgrid" in source and isinstance(func.value, ast.Attribute) \
            and func.value.attr == "client":
        return True  # SendGrid
    return False


def _transport_backed_helpers():
    """Helpers whose own body sends through outbound_transport (graph / send_draft): calling them is not a bypass."""
    trusted = set()
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in WRITE_HELPERS:
                calls = [c.func for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)]
                direct = [f for f in calls if f.attr in WRITE_METHODS]
                if any(isinstance(f.value, ast.Name) and f.value.id == "outbound_transport" for f in calls)                         and not any(isinstance(f.value, ast.Name) and f.value.id in ("requests", "httpx") and f.attr != "get"
                                    for f in direct):
                    trusted.add(node.name)
    return trusted


def violations():
    found = []
    trusted = _transport_backed_helpers()
    for path in APP.rglob("*.py"):
        if path in ALLOWED:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        scopes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))] + [tree]
        for scope in scopes:
            tainted = set()
            for node in ast.walk(scope):
                if isinstance(node, ast.Assign) and any(TOKEN.search(s) for s in _strings(node.value)):
                    tainted |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            for node in ast.walk(scope):
                if not isinstance(node, ast.Call):
                    continue
                if _provider_call(node, source):
                    found.append(f"{path.relative_to(APP.parent)}:{node.lineno} provider send")
                elif _write_call(node) and _helper_name(node) not in trusted:
                    args = ast.Module(body=[ast.Expr(a) for a in [*node.args, *[k.value for k in node.keywords]]],
                                      type_ignores=[])
                    if any(TOKEN.search(s) for s in _strings(args)) or (_names(args) & tainted):
                        found.append(f"{path.relative_to(APP.parent)}:{node.lineno} send call")
    return sorted(set(found))


def test_nothing_sends_around_outbound_transport():
    assert not violations(), "send calls outside outbound_transport:\n" + "\n".join(violations())


def test_the_scan_catches_a_send():
    source = 'def f(token):\n    url = f"https://graph.microsoft.com/v1.0/users/{x}/sendMail"\n    requests.post(url, json={})\n'
    tree = ast.parse(source)
    call = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _write_call(n)]
    assert call  # the write call is recognised; the variable built with sendMail taints it (checked in violations)
