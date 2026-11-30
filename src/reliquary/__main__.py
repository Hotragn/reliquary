"""Run the CLI with ``python -m reliquary``, without the console script."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
