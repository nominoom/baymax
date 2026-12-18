"""CLI entry point: `python -m tests.evals [--model <name>] [--offline] [--judge] [--limit N]`."""
from __future__ import annotations

import argparse
import asyncio
import sys

from tests.evals.runner import format_eval_table, run_eval_suite


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Baymax evaluation harness.")
    parser.add_argument("--model", default=None, help="Run against a real OpenAI model (e.g. gpt-5.4-mini).")
    parser.add_argument("--offline", action="store_true", help="Run against recorded fixtures (default when --model omitted).")
    parser.add_argument("--judge", action="store_true", help="Enable lightweight LLM-as-judge for tone & brevity (live mode).")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of eval cases to run.")
    args = parser.parse_args()

    use_offline = args.offline or not args.model
    report = asyncio.run(
        run_eval_suite(
            model=args.model,
            offline=use_offline,
            judge=args.judge,
            limit=args.limit,
        )
    )
    print(format_eval_table(report))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
