"""The CLI and hooks run on every developer host with only the stdlib (base install, no `server` extra)."""
import subprocess
import sys

BLOCKED = ["fastapi", "fastembed", "sqlite_vec", "mcp", "pydantic", "pydantic_settings", "uvicorn", "httpx", "dotenv"]

SCRIPT = f"""
import importlib.abc, sys

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {BLOCKED!r}:
            raise ImportError("blocked server dependency: " + name)

sys.meta_path.insert(0, Block())
import app.cli, app.hooks, app.agy, app.project
"""


def test_cli_and_hooks_import_without_server_deps():
    result = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
