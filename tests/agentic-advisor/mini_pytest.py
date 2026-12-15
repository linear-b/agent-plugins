"""The few pytest features the Python cases use, stdlib only: CI has no pytest. Import it before the hooks."""

import inspect
import os
import pathlib
import shutil
import sys
import tempfile
import time
import traceback

sys.dont_write_bytecode = True  # keep __pycache__ out of the shipped hooks folder
HOOKS = pathlib.Path(__file__).resolve().parents[2] / "plugins" / "agentic-advisor" / "hooks"
sys.path.insert(0, str(HOOKS))

# The developer's own settings and accounts stay out, and nothing can reach a real server.
for _name in [n for n in os.environ if n.startswith(("LINEARB_", "AGENTIC_ADVISOR_"))]:
    del os.environ[_name]
_home = tempfile.mkdtemp()
os.environ.update(HOME=_home, XDG_CACHE_HOME=f"{_home}/cache", LINEARB_API_URL="http://127.0.0.1:9")

_fixtures = {}


def fixture(fn):
    _fixtures[fn.__name__] = fn
    return fn


class mark:
    @staticmethod
    def parametrize(names, values):
        names = [n.strip() for n in names.split(",")] if isinstance(names, str) else names

        def wrap(fn):
            fn.cases = [dict(zip(names, v if len(names) > 1 else [v])) for v in values]
            return fn

        return wrap


class MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setattr(self, target, name, value):
        self._undo.append((setattr, target, name, getattr(target, name)))
        setattr(target, name, value)

    def setenv(self, name, value):
        old = os.environ.get(name)
        self._undo.append((os.environ.__setitem__, name, old) if old is not None else (os.environ.pop, name, None))
        os.environ[name] = value

    def undo(self):
        while self._undo:
            fn, *args = self._undo.pop()
            fn(*args)


def _run(fn, given):
    patch, tmp = MonkeyPatch(), os.path.realpath(tempfile.mkdtemp())
    ready = {**given, "monkeypatch": patch, "tmp_path": pathlib.Path(tmp)}

    def call(f):
        for name in inspect.signature(f).parameters:
            if name not in ready:
                ready[name] = call(_fixtures[name])
        return f(**{name: ready[name] for name in inspect.signature(f).parameters})

    try:
        call(fn)
    finally:
        patch.undo()
        time.tzset()
        shutil.rmtree(tmp, ignore_errors=True)


def main(namespace):
    passed = failed = 0
    for name, fn in list(namespace.items()):
        if not name.startswith("test_"):
            continue
        for i, given in enumerate(getattr(fn, "cases", [{}])):
            label = f"{name}[{i}]" if given else name
            try:
                _run(fn, given)
                passed += 1
                print(f"ok   {label}", flush=True)
            except Exception:
                failed += 1
                print(f"FAIL {label}", flush=True)
                traceback.print_exc()
    shutil.rmtree(_home, ignore_errors=True)
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
