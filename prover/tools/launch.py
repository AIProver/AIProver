"""Start a program in the sandbox for compute.py.

    launch.py limit PROGRAM ARGUMENT...      the program, its files kept below 200 MB, beyond which Mathlib's
                                             `lrat_proof` checks no certificate
    launch.py print FILE PATH ARGUMENT...    the Python script PATH, its output written to FILE
"""

import os
import resource
import runpy
import sys

if sys.argv[1] == "limit":
    resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 2**20,) * 2)
    os.execv(sys.argv[2], sys.argv[2:])
sys.stdout = open(sys.argv[2], "w")
sys.argv = sys.argv[3:]
runpy.run_path(sys.argv[0], run_name="__main__")
