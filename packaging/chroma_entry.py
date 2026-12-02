"""Entry point for the packaged app (PyInstaller). Same as the `chroma` command."""

import sys

from chroma.cli import main

if __name__ == "__main__":
    sys.exit(main())
