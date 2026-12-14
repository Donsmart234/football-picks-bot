"""Run every offline test file: python tests/run_all.py (exit 1 on any failure)."""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
bad = []
for t in sorted(HERE.glob("test_*.py")):
    r = subprocess.run([sys.executable, str(t)], capture_output=True, text=True)
    print(f"{'ok  ' if r.returncode == 0 else 'FAIL'} {t.name}")
    if r.returncode:
        bad.append(t.name)
        print(r.stdout[-1500:], r.stderr[-1500:])
print(f"\n{len(bad)} failed" if bad else "\nall test files passed")
sys.exit(1 if bad else 0)
