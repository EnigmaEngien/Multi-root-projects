"""Lifecycle hooks for Multi-Root Projects.

Installation has no dependencies or required runtime state beyond Git and GitPython,
which are already Agent Zero framework dependencies. Project repositories and their
configuration are user data and deliberately survive plugin removal.
"""

from __future__ import annotations

import importlib
import shutil
import sys
from pathlib import Path

PLUGIN_PACKAGE = "usr.plugins.multi_root_projects"


def install() -> None:
    """Verify the existing runtime prerequisite; safe to run repeatedly."""
    if not shutil.which("git"):
        raise RuntimeError("Multi-Root Projects requires the 'git' executable.")
    _clear_plugin_bytecode()


def pre_update() -> None:
    _clear_loaded_modules()


def uninstall() -> None:
    """Release imported modules only; never delete repositories or project settings."""
    _clear_loaded_modules()


def _clear_loaded_modules() -> None:
    for module_name in list(sys.modules):
        if module_name == PLUGIN_PACKAGE or module_name.startswith(f"{PLUGIN_PACKAGE}."):
            sys.modules.pop(module_name, None)
    importlib.invalidate_caches()


def _clear_plugin_bytecode() -> None:
    root = Path(__file__).resolve().parent
    for cache_dir in root.rglob("__pycache__"):
        shutil.rmtree(cache_dir, ignore_errors=True)
