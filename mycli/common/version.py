"""Version reporting shared by all mycli tools.

The distribution version (pyproject) is the base. When tools run through
shims installed by install.sh, the shim exports MYCLI_INSTALL_DIR, whose
VERSION file carries a git stamp (git describe) written at install time.
That makes deployed binaries self-report their exact source version, e.g.:

    opensearch-query --version
    opensearch-query (mycli) 0.1.0+d4b589d-dirty (built 2026-11-17T08:00:00)
"""

from __future__ import annotations

import os
import sys

DIST_NAME = "mycli"
_STAMP_FILE = "VERSION"


def get_version() -> str:
    """Return the install stamp when known, else the package metadata version.

    The stamp (written by install.sh) is the authoritative deployed version,
    e.g. "0.1.0+gd4b589d-dirty". Without it (dev checkout, no installer), fall
    back to the pyproject version from package metadata.
    """
    stamp = _install_stamp()
    if stamp:
        return stamp
    try:
        from importlib.metadata import version

        return version(DIST_NAME)
    except Exception:
        return "0+unknown"


def _install_stamp() -> str:
    install_dir = os.environ.get("MYCLI_INSTALL_DIR", "")
    if not install_dir:
        return ""
    try:
        with open(os.path.join(install_dir, _STAMP_FILE)) as fh:
            return fh.readline().strip()
    except OSError:
        return ""


def install_built() -> str:
    """Build timestamp recorded at install time (second line of VERSION), if any."""
    install_dir = os.environ.get("MYCLI_INSTALL_DIR", "")
    if not install_dir:
        return ""
    try:
        with open(os.path.join(install_dir, _STAMP_FILE)) as fh:
            fh.readline()
            return fh.readline().strip()
    except OSError:
        return ""


def print_version(tool_name: str) -> None:
    """Print a one-line, script-parseable version string.

    Format: "<tool> (mycli) <version> (built <ts>)" — version is field 3.
    """
    built = install_built()
    suffix = f" (built {built})" if built else ""
    print(f"{tool_name} (mycli) {get_version()}{suffix}")
