"""`python -m netmon.scriptrunner`: start the script runner (architecture § IT.13.2). The
`netmon script-runner` subcommand comes later (shared cli.py, after the network lead's review)."""

import sys

from netmon.scriptrunner.server import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
