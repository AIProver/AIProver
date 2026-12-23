"""The web server. The variables of .env are set before its modules, which read some of them, are imported."""

import os

from prover.utils import ROOT


def load_env(path):
    """Sets the variables of a NAME=value file that are not set already."""
    for line in path.read_text().splitlines() if path.is_file() else []:
        name, equals, value = line.strip().partition("=")
        if equals and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("'\""))


load_env(ROOT / ".env")
