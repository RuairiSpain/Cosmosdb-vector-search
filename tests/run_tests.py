"""Fallback runner when pytest is unavailable: python tests/run_tests.py"""
import importlib.util
import sys
import traceback
from pathlib import Path

here = Path(__file__).parent
spec = importlib.util.spec_from_file_location("conftest", here / "conftest.py")
importlib.util.module_from_spec(spec).__loader__.exec_module(importlib.util.module_from_spec(spec))
failed = passed = 0
for path in sorted(here.glob("test_*.py")):
    s = importlib.util.spec_from_file_location(path.stem, path)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    for name in dir(m):
        if name.startswith("test_"):
            try:
                getattr(m, name)()
                passed += 1
            except Exception:
                failed += 1
                print(f"FAIL {path.name}::{name}")
                traceback.print_exc()
print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
