"""The outside programs of the electronics chain, and where to find them (ADR-033).

None of them is a dependency of the compiler: each is found on the machine, or its
absence is said, with the command that installs it. ``ptahcad doctor`` prints this list.

* KiCad (``kicad-cli`` and its Python): footprints, copper fill, design rules, Gerbers;
* Java and Freerouting: tracks and vias;
* ngspice: a second opinion on the circuit simulation.

Freerouting and KiCad are GPL programs run as separate processes, on files.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from ptahcad.pcb.kicad_run import footprint_dir, kicad_python

FREEROUTING_VERSION = "2.6.0"
FREEROUTING_URL = (
    "https://repo1.maven.org/maven2/app/freerouting/freerouting/"
    f"{FREEROUTING_VERSION}/freerouting-{FREEROUTING_VERSION}-executable.jar"
)
JAVA_NEEDED = 25  # class files of Freerouting 2.6
LIBRARIES = (
    "scipy",
    "threadpoolctl",
    "pyamg",
    "skimage",
    "wasmtime",
)  # what the extra "pcb" brings
DATA_DIR = Path(os.environ.get("PTAHCAD_TOOLS", Path.home() / ".local" / "share" / "ptahcad"))
_JAVA_PLACES = (  # folder, then what to look for in it
    ("/usr/lib/jvm", "java-*/bin/java"),
    ("/opt/homebrew/opt/openjdk", "bin/java"),
    ("/usr/local/opt/openjdk", "bin/java"),
    ("/Library/Java/JavaVirtualMachines", "*/Contents/Home/bin/java"),
)


SOLIDS = tuple(f"KICAD{v}_3DMODEL_DIR" for v in (6, 7, 8, 9))  # each library names its own
_SOLID_PLACES = (
    "/usr/share/kicad/3dmodels",
    "/Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels",
)


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    role: str  # what the chain does with it
    found: str | None  # path, or None
    version: str | None
    install: str  # how to install it on this machine

    def to_json(self) -> dict[str, str | None]:
        return {
            "name": self.name,
            "role": self.role,
            "found": self.found,
            "version": self.version,
            "install": self.install,
        }


def _run(command: list[str]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout + done.stderr


def java_version(java: str) -> int | None:
    match = re.search(r'version "(\d+)', _run([java, "-version"]))
    return int(match.group(1)) if match else None


def java() -> str | None:
    """A Java recent enough for Freerouting: $PTAHCAD_JAVA, the PATH, the usual places."""
    candidates = [os.environ.get("PTAHCAD_JAVA"), shutil.which("java")]
    for folder, pattern in _JAVA_PLACES:
        candidates += sorted((str(p) for p in Path(folder).glob(pattern)), reverse=True)
    for path in candidates:
        if path and Path(path).exists():
            version = java_version(path)
            if version is not None and version >= JAVA_NEEDED:
                return path
    return None


def freerouting() -> str | None:
    """The Freerouting program: $PTAHCAD_FREEROUTING, or the data directory of PtahCAD."""
    given = os.environ.get("PTAHCAD_FREEROUTING")
    if given:
        return given if Path(given).is_file() else None
    found = sorted(DATA_DIR.glob("freerouting-*.jar"))
    return str(found[-1]) if found else None


def kicad_cli() -> str | None:
    given = os.environ.get("PTAHCAD_KICAD_CLI") or shutil.which("kicad-cli")
    if given:
        return given
    mac = Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    return str(mac) if mac.exists() else None


def _how(mac: str, linux: str) -> str:
    return mac if platform.system() == "Darwin" else linux


def _first_line(command: list[str]) -> str | None:
    lines = [s for s in _run(command).splitlines() if s.strip()]
    named = [s for s in lines if re.search(r"\d", s)]  # some programs begin with a frame
    return (named or lines)[0].strip() if lines else None


def _digits(line: str | None) -> str | None:
    """The version number in a line of presentation, ``** ngspice-42 : Circuit...``."""
    found = re.search(r"\d[\d.]*", line or "")
    return found.group(0) if found else line


def survey() -> tuple[Tool, ...]:
    """Every tool of the chain, found or not, with its version."""
    cli, python, prints = kicad_cli(), kicad_python(), footprint_dir()
    jvm, router = java(), freerouting()
    spice = shutil.which("ngspice")
    kicad = _how("brew install --cask kicad", "apt install kicad kicad-footprints")

    def version(path: str | None, args: list[str]) -> str | None:
        return _first_line([path, *args]) if path else None

    return (
        Tool("KiCad", "files for the board house", cli, version(cli, ["version"]), kicad),
        Tool("KiCad's Python", "copper and design rules", python, None, kicad),
        Tool("KiCad's footprints", "pads of the parts", prints, None, kicad),
        Tool(
            "Java",
            "runs Freerouting",
            jvm,
            str(java_version(jvm)) if jvm else None,
            _how("brew install openjdk", f"apt install openjdk-{JAVA_NEEDED}-jre-headless"),
        ),
        Tool(
            "Freerouting",
            "draws the tracks",
            router,
            Path(router).stem.removeprefix("freerouting-").removesuffix("-executable")
            if router
            else None,
            f"curl -fL --create-dirs -o {DATA_DIR}/freerouting-{FREEROUTING_VERSION}.jar "
            f"{FREEROUTING_URL}",
        ),
        Tool(
            "ngspice",
            "second opinion on the simulation",
            spice,
            _digits(version(spice, ["-v"])),
            _how("brew install ngspice", "apt install ngspice"),
        ),
    )


def solids() -> dict[str, str]:
    """The variables that tell KiCad where the solids of its parts are; none when they are not
    on this machine: the parts are then plain boxes."""
    named = [os.environ.get(name) for name in SOLIDS]
    found = next((d for d in (*named, *_SOLID_PLACES) if d and Path(d).is_dir()), None)
    return dict.fromkeys(SOLIDS, found) if found else {}


def missing_libraries() -> tuple[str, ...]:
    """The Python libraries of the chain that are not installed."""
    return tuple(name for name in LIBRARIES if find_spec(name) is None)


def missing_for_order() -> tuple[Tool, ...]:
    """What must be installed before a board can be routed and exported."""
    return tuple(t for t in survey() if t.found is None and t.name != "ngspice")
