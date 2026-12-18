"""Entry point: `python -m baymax_discord [--api-only]`."""
from __future__ import annotations

import argparse
import asyncio

from baymax_discord.app import run_module


def main() -> None:
    parser = argparse.ArgumentParser(description="Baymax Discord Server Management Module")
    parser.add_argument(
        "--api-only",
        action="store_true",
        help="Run only the loopback Module API v1 server without connecting to Discord Gateway.",
    )
    args = parser.parse_args()
    asyncio.run(run_module(api_only=args.api_only))


if __name__ == "__main__":
    main()
