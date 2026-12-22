"""The tests import the modules of prover/ by their bare names, as the programs there do."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "prover"))
