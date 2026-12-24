"""All tests in six processes at once: one after another they take half an hour on Windows."""
import subprocess
import sys
import unittest
from pathlib import Path

tests = Path(__file__).resolve().parent.parent / "tests"


def names(suite):
    return [name for part in suite for name in (names(part) if isinstance(part, unittest.TestSuite) else [part.id()])]


found = names(unittest.defaultTestLoader.discover(str(tests)))
parts = [subprocess.Popen([sys.executable, "-B", "-m", "unittest", "-v", *found[n::6]], cwd=tests, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for n in range(6)]
for part in parts:
    sys.stdout.buffer.write(part.communicate()[0])
sys.exit(any(part.returncode for part in parts))
