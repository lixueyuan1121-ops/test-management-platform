"""Shared rules for fresh installations and in-place upgrades. Standard library only."""
from pathlib import PurePosixPath

EXCLUDE_DIRS = {
    "node_modules", "evidence", "cases", "platform", "__pycache__", ".git", ".remember",
    "accounts", "output", "screenshots", "logs", "test", ".record-outbox", "md-runs",
    "md-pending-reports", "sessions", "pending-reports", "hosts-groups",
}
LAUNCHERS = {"run.sh", "run.cmd", "run-eval.sh", "run-eval.cmd", "run-local.cmd"}
EXCLUDE_FILES = {".env", ".DS_Store", "selectors.json.bak", ".runner-version"} | LAUNCHERS
EXCLUDE_SUFFIXES = (".test.mjs", ".zip", ".log", ".encoding-backup", ".bak", ".pyc")
PERF_FILES = {"nami-perfdog.mjs", "report-logic.mjs", "vendor/uplot.css", "vendor/uplot.js"}
SHARED_RUNTIME = "gui-mcp/playwright-runtime.mjs"


def include_file(path, *, initial=False):
    p = PurePosixPath(path)
    if any(part in EXCLUDE_DIRS for part in p.parts[:-1]):
        return False
    if initial and path in LAUNCHERS:
        return True
    if p.name.startswith(".env.") and p.name != ".env.example":
        return False
    return p.name not in EXCLUDE_FILES and not p.name.endswith(EXCLUDE_SUFFIXES)
