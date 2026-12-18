#!/usr/bin/env python3
"""Compare the working tree's search speed against a base ref, for local work.

Builds the gate's harness (harness.rs) against a git worktree of the base ref
and against this checkout, builds the gate's 80,000-document index once, then
reports per case:

* paired wall-clock timing over alternating rounds: median base and candidate
  latency, the median candidate/base ratio, its relative median deviation and
  how many rounds the candidate won;
* with --instructions, exact instructions per query from valgrind's callgrind,
  taken as the difference between 101 and 1 queries, which is free of timer
  and scheduler noise and is the number to quote for small changes.

Result fingerprints must match on every round, or it exits 1. Unlike
compare.py it never fails on speed: it is for iterating, and the pull request
gate stays the judge. Pin to a quiet core with --cpu for steadier timing.

  python3 ci/search-perf/local.py                         # origin/main
  python3 ci/search-perf/local.py --base HEAD~1 --rounds 21 --cpu 2
  python3 ci/search-perf/local.py --cases and_top10,phrase_top10 --instructions
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
# Keep the checkout free of __pycache__ from importing a sibling script.
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
from compare import CASES, measure  # noqa: E402


def build(source_root, work, harness, target_dir, label):
    """Build the harness against source_root and return a copy of the binary.

    The shared target directory compiles dependencies once across sides and
    runs; the binary is copied out because both sides build to the same path.
    """
    crate = work / f"harness-{label}"
    (crate / "src").mkdir(parents=True)
    (crate / "src" / "main.rs").write_text(harness.read_text())
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "turbo-perf-gate"\nversion = "0.0.0"\nedition = "2021"\n'
        '[dependencies]\ntantivy = { package = "tantivy-turbo", path = '
        + json.dumps(str(source_root.resolve())) + " }\n"
        # Symbols let `perf report` and callgrind name functions; codegen is unchanged.
        "[profile.release]\ndebug = 1\n"
    )
    env = dict(os.environ, CARGO_TARGET_DIR=str(target_dir))
    subprocess.run(
        ["cargo", "build", "--release", "--quiet", "--manifest-path", str(crate / "Cargo.toml")],
        check=True,
        env=env,
    )
    binary = work / f"turbo-perf-gate-{label}"
    shutil.copy2(target_dir / "release" / "turbo-perf-gate", binary)
    return binary


def pinned(command, cpu):
    if cpu is None:
        return command
    if shutil.which("taskset") is None:
        raise SystemExit("--cpu needs taskset")
    return ["taskset", "-c", str(cpu)] + command


def paired_timing(base, candidate, index, rounds, cpu):
    """Alternate base and candidate runs; return per-case lists of latencies."""
    times = {name: ([], []) for name in CASES}
    for round_ in range(rounds):
        order = [("base", base), ("candidate", candidate)]
        if round_ % 2:
            order.reverse()
        results = {}
        for label, binary in order:
            results[label] = measure_pinned(binary, index, cpu)
        for name in CASES:
            if results["base"][name][1] != results["candidate"][name][1]:
                print(f"FAIL {name}: result fingerprint differs from the base")
                raise SystemExit(1)
            times[name][0].append(results["base"][name][0])
            times[name][1].append(results["candidate"][name][0])
    return times


def measure_pinned(binary, index, cpu):
    if cpu is None:
        return measure(binary, index)
    # compare.measure runs the binary directly; wrap it in taskset here.
    wrapper = binary.with_name(binary.name + "-pinned")
    wrapper.write_text(f"#!/bin/sh\nexec taskset -c {int(cpu)} {binary} \"$@\"\n")
    wrapper.chmod(0o755)
    return measure(wrapper, index)


def summarize(base_times, candidate_times):
    """Median latencies (ns), median paired ratio, relative MAD and win count."""
    ratios = [c / b for b, c in zip(base_times, candidate_times)]
    ratio = statistics.median(ratios)
    mad = statistics.median(abs(x - ratio) for x in ratios) / ratio
    wins = sum(r < 1 for r in ratios)
    return statistics.median(base_times), statistics.median(candidate_times), ratio, mad, wins


COLLECTED = re.compile(r"Collected\s*:\s*(\d+)")


def parse_collected(stderr):
    match = COLLECTED.search(stderr)
    if not match:
        raise ValueError("callgrind printed no instruction total")
    return int(match.group(1))


def instructions_per_query(binary, index, case, work):
    totals = []
    for iterations in (1, 101):
        env = dict(os.environ, TURBO_PERF_CASE=case, TURBO_PERF_ITERS=str(iterations))
        out = work / f"callgrind.{binary.name}.{case}.{iterations}"
        run = subprocess.run(
            ["valgrind", "--tool=callgrind", f"--callgrind-out-file={out}", str(binary), "measure", str(index)],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        totals.append(parse_collected(run.stderr))
    return (totals[1] - totals[0]) // 100


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="origin/main", help="git ref to compare against (default origin/main)")
    parser.add_argument("--rounds", type=int, default=11, help="paired timing rounds (default 11)")
    parser.add_argument("--cpu", type=int, help="pin every run to this CPU with taskset")
    parser.add_argument("--cases", help="comma-separated subset of cases for the report")
    parser.add_argument("--instructions", action="store_true", help="also count instructions per query with callgrind")
    parser.add_argument(
        "--target-dir",
        type=pathlib.Path,
        default=pathlib.Path.home() / ".cache" / "tantivy-turbo-perf",
        help="shared cargo target directory, kept between runs (default ~/.cache/tantivy-turbo-perf)",
    )
    args = parser.parse_args()
    cases = args.cases.split(",") if args.cases else list(CASES)
    unknown = sorted(set(cases) - set(CASES))
    if unknown:
        raise SystemExit(f"unknown cases: {', '.join(unknown)}; choose from {', '.join(CASES)}")
    if args.instructions and shutil.which("valgrind") is None:
        raise SystemExit("--instructions needs valgrind")

    root = pathlib.Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], text=True, capture_output=True, check=True).stdout.strip())
    harness = HERE / "harness.rs"
    with tempfile.TemporaryDirectory(prefix="turbo-perf-local-") as tmp:
        work = pathlib.Path(tmp)
        base_src = work / "base-src"
        subprocess.run(["git", "-C", str(root), "worktree", "add", "--quiet", "--detach", str(base_src), args.base], check=True)
        try:
            print(f"building {args.base} and the working tree ...", file=sys.stderr)
            base = build(base_src, work, harness, args.target_dir, "base")
            candidate = build(root, work, harness, args.target_dir, "candidate")
            index = work / "index"
            subprocess.run([str(base), "build", str(index)], check=True)

            print(f"timing {args.rounds} paired rounds ...", file=sys.stderr)
            times = paired_timing(base, candidate, index, args.rounds, args.cpu)
            print(f"\n{args.base} -> working tree, {args.rounds} paired rounds")
            print(f"{'case':14s} {'base':>10s} {'candidate':>10s} {'ratio':>7s} {'mad':>6s} {'wins':>6s}")
            for name in cases:
                b, c, ratio, mad, wins = summarize(*times[name])
                print(f"{name:14s} {b / 1000:8.1f}us {c / 1000:8.1f}us {ratio:7.3f} {mad:6.1%} {wins:>3d}/{args.rounds}")

            if args.instructions:
                print("\ninstructions per query (callgrind, 101 minus 1 queries)")
                print(f"{'case':14s} {'base':>12s} {'candidate':>12s} {'change':>8s}")
                for name in cases:
                    b = instructions_per_query(base, index, name, work)
                    c = instructions_per_query(candidate, index, name, work)
                    print(f"{name:14s} {b:12,d} {c:12,d} {(c - b) / b:8.1%}")
        finally:
            subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(base_src)], check=False)


if __name__ == "__main__":
    main()
