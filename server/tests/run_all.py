"""Runner mínimo: `python tests/run_all.py` (não precisa de pytest; pytest também funciona)."""
import importlib
import inspect
import pathlib
import sys
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def main() -> int:
    passed = failed = 0
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        mod = importlib.import_module(path.stem)
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if not name.startswith("test_") or fn.__module__ != mod.__name__:
                continue
            try:
                fn()
                passed += 1
                print(f"  ok   {path.stem}::{name}")
            except Exception:
                failed += 1
                print(f"  FAIL {path.stem}::{name}")
                traceback.print_exc()
    print(f"\n{passed} passaram, {failed} falharam")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
