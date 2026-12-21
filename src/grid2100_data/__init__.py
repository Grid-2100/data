"""Independent, restartable Grid 2100 data acquisition."""

from pathlib import Path

# Editable installs use the tracked originals. Wheels carry the same pinned inputs.
_PACKAGE = Path(__file__).resolve().parent
RESOURCES = _PACKAGE / "resources"
if not RESOURCES.is_dir():
    RESOURCES = _PACKAGE.parents[1]
