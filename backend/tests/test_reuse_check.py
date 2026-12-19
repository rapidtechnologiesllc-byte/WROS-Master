"""#803: gate 53b reuse check -- a new backend function must not repeat existing logic under another name,
and a '# reuse-ok' escape needs a reason."""
import importlib.util
import pathlib

_SPEC = importlib.util.spec_from_file_location(
    "reuse_check", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "reuse_check.py")
reuse_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reuse_check)

EXISTING = '''
def load_user(db, uid):
    row = db.query(User).filter(User.id == uid).first()
    if row is None:
        raise ValueError("no such user")
    row.touched = True
    return row
'''


def _index(source, path="backend/app/existing.py"):
    return reuse_check.existing_runs({path: source})


def test_same_logic_under_a_different_name_is_blocked():
    new = '''
def fetch_person(session, pid):
    found = session.query(Person).filter(Person.id == pid).first()
    if found is None:
        raise KeyError("missing")
    found.touched = True
    return found
'''
    problems = reuse_check.redundant_in(new, "backend/app/new.py", _index(EXISTING))
    assert problems and "backend/app/existing.py" in problems[0]


def test_distinct_logic_passes():
    new = '''
def total_hours(entries):
    hours = [e.hours for e in entries]
    total = sum(hours)
    return round(total, 2)
'''
    assert reuse_check.redundant_in(new, "backend/app/new.py", _index(EXISTING)) == []


def test_a_function_is_never_compared_with_itself():
    own = EXISTING
    assert reuse_check.redundant_in(own, "backend/app/existing.py", _index(own, "backend/app/existing.py")) == []


def test_a_bare_reuse_ok_is_refused_and_a_reasoned_one_passes():
    assert reuse_check.reuse_ok_problem("def load(x):  # reuse-ok") is not None
    assert reuse_check.reuse_ok_problem("def load(x):  # reuse-ok: legacy export keeps its own copy") is None
    assert reuse_check.reuse_ok_problem("def load(x):") is None


def test_added_lines_are_read_from_the_diff():
    diff = "\n".join([
        "diff --git a/backend/app/x.py b/backend/app/x.py",
        "--- a/backend/app/x.py",
        "+++ b/backend/app/x.py",
        "@@ -10,0 +11,3 @@ def a():",
        "+one",
        "+two",
        "+three",
        "@@ -40 +44 @@",
        "+replaced",
    ])
    assert reuse_check.added_lines(diff) == {"backend/app/x.py": [(11, 13), (44, 44)]}
