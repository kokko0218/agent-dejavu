import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_external_imports():
    allowed = set(getattr(sys, "stdlib_module_names", ())) | {
        "__future__", "argparse", "collections", "dataclasses", "datetime", "fcntl", "fnmatch",
        "hashlib", "http", "importlib", "json", "math", "os", "pathlib", "re", "secrets", "subprocess",
        "sys", "tempfile", "time", "traceback", "contextlib", "typing", "unicodedata", "urllib",
        "zoneinfo", "dejavu",
    }
    failures = []
    for path in (ROOT / "src/dejavu").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        optional_imports = {
            node for attempt in ast.walk(tree) if isinstance(attempt, ast.Try)
            and any(isinstance(handler.type, ast.Name) and handler.type.id == "ImportError"
                    for handler in attempt.handlers)
            for node in attempt.body
        }
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            for name in names:
                if name == "numpy" and path.name == "semantic.py" and node in optional_imports:
                    continue
                if name.split(".")[0] not in allowed:
                    failures.append(f"{path.name}:{node.lineno}: {name}")
    assert not failures, failures


def test_private_terms_absent():
    # Construct the search strings so the scanner can check this test file too.
    fragments = [("AI", "-vault"), ("AI", "_workspace"), ("ko", "ki"), ("re", "na"),
                 ("/", "Users/"), ("D-", "20"), ("TASK-", "20")]
    pattern = re.compile("|".join(re.escape("".join(parts)) for parts in fragments), re.I)
    paths = [ROOT / "README.md"]
    for folder in ("src", "tests", "examples"):
        paths.extend(path for path in (ROOT / folder).rglob("*") if path.is_file()
                     and "__pycache__" not in path.parts and not any(p.endswith(".egg-info") for p in path.parts))
    matches = [(str(path.relative_to(ROOT)), number)
               for path in paths for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
               if pattern.search(line)]
    assert not matches, matches
