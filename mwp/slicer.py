"""A slicer for the runs: PrusaSlicer (the copy the pipeline installs) with a Sovol SV04 profile, as `sv04-slice`.

Rounds that ask for G-code get a command that slices an STL for the user's printer, a Sovol SV04 in single mode with
its left extruder. The printer settings (bed, height, start and end code, limits) come from Sovol's own Cura profile
(slicer_profiles/sovol-sv04-single-left.ini says where each came from); the run chooses the print settings.
"""
import os
import re
import shlex
from pathlib import Path

from . import config

ROOT = config.DATA / "engines" / "prusaslicer"
PROFILES = Path(__file__).resolve().parent / "slicer_profiles"
SV04 = PROFILES / "sovol-sv04-single-left.ini"
COMMAND = "sv04-slice"


def _version_key(name):
    return tuple(int(x) for x in re.findall(r"\d+", name))


def app():
    """The newest installed PrusaSlicer.app, or None."""
    if not ROOT.is_dir():
        return None
    found = [p / "PrusaSlicer.app" for p in ROOT.iterdir()
             if re.fullmatch(r"\d+(\.\d+)*", p.name)
             and (p / "PrusaSlicer.app" / "Contents" / "MacOS" / "PrusaSlicer").is_file()]
    return max(found, key=lambda a: _version_key(a.parent.name)) if found else None


def version():
    a = app()
    return a.parent.name if a else None


def binary():
    a = app()
    return Path(os.path.realpath(a / "Contents" / "MacOS" / "PrusaSlicer")) if a else None


def wanted(task):
    """Whether a task asks for G-code."""
    return bool(re.search(r"\bg-?code\b", task or "", re.I))


SCRIPT = """#!/bin/zsh -f
# {command}: PrusaSlicer {version} with a Sovol SV04 profile (single mode, left extruder, PLA). The printer's settings
# come from Sovol's own profile; choose the print settings with PrusaSlicer's options.
# Usage: {command} MODEL.stl [-o OUT.gcode] [PrusaSlicer options, for example --fill-density 15% --perimeters 3]
if [[ $# -eq 0 || $1 == -h || $1 == --help ]]; then
  sed -n '2,4p' "$0" | cut -c3-
  echo "The profile: {profile}"
  echo "PrusaSlicer's own options: {binary} --help-fff"
  exit 0
fi
out=""; stl=""; prev=""
for a in "$@"; do
  if [[ $prev == -o || $prev == --output ]]; then out=$a; fi
  if [[ $a == --output=* ]]; then out=${{a#--output=}}; fi
  if [[ $a == *.[sS][tT][lL] ]]; then stl=$a; fi
  prev=$a
done
{binary_q} --datadir "$TMPDIR/prusaslicer" --export-gcode --load {profile_q} "$@" || exit $?
[[ -z $out && -n $stl ]] && out=${{stl%.*}}.gcode
if [[ -n $out && -f $out ]]; then
  echo "G-code: $out"
  grep -E '^; (total filament used \\[g\\]|estimated printing time \\(normal mode\\)) =' "$out" | sed 's/^; /  /'
fi
"""


def write_command(run_dir):
    """The `sv04-slice` command in the run's own tools folder. Returns that folder (for PATH), or None without
    PrusaSlicer."""
    b = binary()
    if not b:
        return None
    folder = Path(os.path.realpath(run_dir)) / "tools" / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    cmd = folder / COMMAND
    cmd.write_text(SCRIPT.format(command=COMMAND, version=version(), binary=b, binary_q=shlex.quote(str(b)),
                                 profile=SV04, profile_q=shlex.quote(str(SV04))))
    cmd.chmod(0o755)
    return folder


def tools_path(run_dir):
    """The run's tools folder when PrusaSlicer is installed, else None."""
    return Path(os.path.realpath(run_dir)) / "tools" / "bin" if app() else None


def read_roots():
    """Folders the sandbox lets a run read: the app (whose libraries it also maps) and the profiles (read only)."""
    a = app()
    return ([Path(os.path.realpath(a))], [PROFILES]) if a else ([], [])


def note(task):
    """A line for the run's instructions when its task asks for G-code, else ''."""
    if not app() or not wanted(task):
        return ""
    return (f"A slicer is installed: `{COMMAND} MODEL.stl -o MODEL.gcode` slices an STL with PrusaSlicer {version()} "
            "for a Sovol SV04 in single mode with its left extruder, printing PLA. The printer's own settings (bed, "
            "start and end code, speed limits) are already set; choose the print settings with PrusaSlicer's options, "
            f"such as --layer-height, --perimeters, --fill-density or --infill-speed (`{COMMAND} --help`). It reports "
            "the filament used and the estimated print time, which are also written at the end of the G-code.")
