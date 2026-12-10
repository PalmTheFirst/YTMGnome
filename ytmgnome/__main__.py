"""CLI entry point for `python -m ytmgnome`."""

import sys

from ytmgnome.app import main

if __name__ == "__main__":
    sys.exit(main(sys.argv))
