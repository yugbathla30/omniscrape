"""python -m testsite --port 9000"""

from __future__ import annotations

import argparse

from testsite.server import serve


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m testsite", description="Serve the test website.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    options = parser.parse_args()
    serve(options.host, options.port)


if __name__ == "__main__":
    main()
