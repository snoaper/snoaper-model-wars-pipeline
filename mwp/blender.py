"""Blender for the runs: the copy the pipeline installs, and how a run inside the sandbox uses it.

The sandbox gives a run no window server and no GPU, and Blender aborts when its GPU renderers are refused them (macOS
then shows a "Blender quit unexpectedly" dialog). So every Blender in a run loads the run guard
(blender_guard/startup/mwp_run_guard.py, through BLENDER_SYSTEM_SCRIPTS), which renders with Cycles on the CPU.
"""
import os
import re
import shlex
from pathlib import Path

from . import config

ROOT = config.DATA / "engines" / "blender"
GUARD_DIR = Path(__file__).resolve().parent / "blender_guard"


def _version_key(name):
    return tuple(int(x) for x in re.findall(r"\d+", name))


def app():
    """The newest installed Blender.app, or None."""
    if not ROOT.is_dir():
        return None
    found = [p / "Blender.app" for p in ROOT.iterdir()
             if re.fullmatch(r"\d+(\.\d+)*", p.name) and (p / "Blender.app" / "Contents" / "MacOS" / "Blender").is_file()]
    return max(found, key=lambda a: _version_key(a.parent.name)) if found else None


def version():
    a = app()
    return a.parent.name if a else None


def binary():
    a = app()
    return Path(os.path.realpath(a / "Contents" / "MacOS" / "Blender")) if a else None


def write_command(run_dir):
    """A `blender` command in the run's own tools folder. Returns that folder (for PATH), or None without Blender."""
    b = binary()
    if not b:
        return None
    folder = Path(os.path.realpath(run_dir)) / "tools" / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    cmd = folder / "blender"
    cmd.write_text(f"#!/bin/zsh -f\n# Blender {version()} for this run. It renders with Cycles on the CPU: runs have no GPU.\n"
                   f"exec {shlex.quote(str(b))} \"$@\"\n")
    cmd.chmod(0o755)
    return folder


def tools_path(run_dir):
    """The run's tools folder when Blender is installed (whether or not write_command has run yet), else None."""
    return Path(os.path.realpath(run_dir)) / "tools" / "bin" if app() else None


def env():
    """What a run's environment needs so every Blender in it loads the guard."""
    return {"BLENDER_SYSTEM_SCRIPTS": str(GUARD_DIR)} if app() else {}


def read_roots():
    """Folders the sandbox lets a run read: the app (whose libraries it also maps) and the guard."""
    a = app()
    return ([Path(os.path.realpath(a))], [GUARD_DIR]) if a else ([], [])


def note(task):
    """A line for the run's instructions when its task asks for Blender, else ''."""
    if not app() or "blender" not in task.lower():
        return ""
    return (f"Blender {version()} is installed: run it as `blender` in background mode, for example "
            "`blender -b -P scene.py` or `blender -b scene.blend -a`. There is no GPU here, so it renders with Cycles "
            "on the CPU, and Eevee, Workbench, GPU rendering, Grease Pencil and Freestyle are switched off.")
