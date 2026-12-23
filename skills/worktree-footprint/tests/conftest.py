"""Load scripts/wt_prune.py (a PEP 723 script, not a package) as the module `wt_prune`."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "wt_prune.py"
_spec = importlib.util.spec_from_file_location("wt_prune", SCRIPT)
assert _spec and _spec.loader, SCRIPT
_module = importlib.util.module_from_spec(_spec)
sys.modules["wt_prune"] = _module  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(_module)
