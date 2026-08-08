"""Make ``python -m netbench_ci`` behave exactly like ``netbench``."""

import sys

from netbench_ci.cli import main

if __name__ == "__main__":
    sys.exit(main())
