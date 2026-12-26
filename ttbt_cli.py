from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from ttbt import benchmark, forecasts, parse_time, read_history, write_json

LEAGUES = {"elite": ("TT Elite Series", 2024, "elo"), "setka": ("Setka Cup", 2021, "blend"),
           "czech": ("Czech Liga Pro", 2024, "blend")}


def main():
    parser = argparse.ArgumentParser(description="TTBT research: isolated, as-of table tennis forecasts.")
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("benchmark", "forecast"):
        cmd = modes.add_parser(mode)
        cmd.add_argument("--league", choices=LEAGUES, required=True)
        cmd.add_argument("--archive", type=Path, action="append", default=[],
                         help="Bet-Done CSV for this league (repeat for every year)")
        cmd.add_argument("--output", type=Path, required=True, help="New file; refuses to overwrite")
        if mode == "forecast":
            cmd.add_argument("--recent-results", type=Path,
                             help="One audited provider CSV, canonical player names, after archive's last date")
            cmd.add_argument("--fixtures", type=Path, required=True)
            cmd.add_argument("--as-of", type=parse_time, required=True)
            cmd.add_argument("--model", choices=("elo", "set_elo", "blend"))
            cmd.add_argument("--include-model-only", action="store_true",
                             help="separate research forecast list for rows with no verified price")
        else:
            cmd.add_argument("--validation-year", type=int)
            cmd.add_argument("--test-year", type=int, default=2025)
    opts = parser.parse_args()
    league, default_validation, default_model = LEAGUES[opts.league]
    try:
        if opts.mode == "benchmark":
            history, source = read_history(opts.archive, league)
            output = benchmark(history, source, opts.validation_year or default_validation, opts.test_year)
            output["league"] = league
        else:
            recent = [opts.recent_results] if opts.recent_results else []
            history, source = read_history(opts.archive, league, recent, as_of=opts.as_of)
            if not history:
                raise ValueError("No matching finalized results in input")
            output = forecasts(history, opts.fixtures, opts.as_of, opts.model or default_model, league,
                               include_model_only=opts.include_model_only)
            output["inputs"] = {"history": source.files, "counts": dict(source.counts)}
        write_json(opts.output, output)
    except (OSError, ValueError) as error:
        parser.exit(2, f"ttbt: {error}\n")


if __name__ == "__main__":
    main()
