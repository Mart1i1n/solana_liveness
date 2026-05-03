"""
Byzantine Selection Strategy Comparison

Compares three Byzantine selection strategies by measuring the number of
viable candidate shred pairs per leader turn, where a pair is viable if
both biased shred roots are Byzantine. This is the upstream factor in the
two-chain attack's per-turn success rate.

This script does NOT run joint_selection. It only counts how many of the
4096 candidate shred pairs per leader turn have both roots in the
Byzantine set. The count is a direct measurement of f^2 * 4096 under each
strategy, and reveals how much large-validator concentration inflates the
viable pair count.

Usage:
    python selection_compare.py --validator-file solana_validators.json \
                                --f 0.30 --num-turns 1000

Outputs:
    results/selection_compare_results.json
    (also prints a LaTeX-ready table to stdout)
"""

import argparse
import json
import os
import random
import statistics
from typing import List, Set

from turbine_tree_generator import TurbineTreeGenerator, Validator
from stake_sweep import joint_selection


# ============================================================
# Byzantine Selection Strategies
# ============================================================

def select_uniform(validators: List[Validator], n: int, total_stake: int,
                   target_frac: float) -> Set[int]:
    """Draw validators uniformly at random until cumulative stake reaches target."""
    indices = list(range(n))
    random.shuffle(indices)
    byz: Set[int] = set()
    byz_stake = 0
    for idx in indices:
        if byz_stake / total_stake >= target_frac - 0.005:
            break
        byz.add(idx)
        byz_stake += validators[idx].stake
    return byz


def select_stake_weighted(validators: List[Validator], n: int, total_stake: int,
                          target_frac: float) -> Set[int]:
    """Draw validators with probability proportional to stake, without replacement."""
    remaining = list(range(n))
    byz: Set[int] = set()
    byz_stake = 0
    while remaining and byz_stake / total_stake < target_frac - 0.005:
        weights = [validators[i].stake for i in remaining]
        idx = random.choices(remaining, weights=weights, k=1)[0]
        byz.add(idx)
        byz_stake += validators[idx].stake
        remaining.remove(idx)
    return byz


def select_top_k(validators: List[Validator], n: int, total_stake: int,
                 target_frac: float) -> Set[int]:
    """Pick the k largest validators whose combined stake first reaches target."""
    sorted_indices = sorted(range(n), key=lambda i: validators[i].stake, reverse=True)
    byz: Set[int] = set()
    byz_stake = 0
    for idx in sorted_indices:
        if byz_stake / total_stake >= target_frac - 0.005:
            break
        byz.add(idx)
        byz_stake += validators[idx].stake
    return byz


STRATEGIES = {
    "uniform": select_uniform,
    "stake_weighted": select_stake_weighted,
    "top_k": select_top_k,
}


# ============================================================
# Viable Pair Counting
# ============================================================

def measure_turn(generator: TurbineTreeGenerator,
                 byzantine_set: Set[int],
                 honest_set: Set[int],
                 total_stake: int,
                 validators: List[Validator],
                 f: float) -> tuple:
    """
    For one leader turn, count both:
      - viable pairs: (j1, j2) where both biased shred roots are Byzantine
      - success pairs: viable pairs where joint_selection finds a valid
        two-chain partition
    Returns (viable_count, success_count).
    """
    slot = random.randint(100000, 999999)
    trees_t = generator.generate_block_trees(slot, num_shreds=64)
    trees_t1 = generator.generate_block_trees(slot + 1, num_shreds=64)

    byz_shreds_t = [i for i in range(64)
                    if trees_t[i].root_node.validator_idx in byzantine_set]
    byz_shreds_t1 = [i for i in range(64)
                     if trees_t1[i].root_node.validator_idx in byzantine_set]

    viable = len(byz_shreds_t) * len(byz_shreds_t1)

    # Two-chain deadlock condition bounds
    lower_bound = (1 - f) - 0.38
    upper_bound = 0.38

    success = 0
    for j1 in byz_shreds_t:
        for j2 in byz_shreds_t1:
            result = joint_selection(trees_t[j1], trees_t1[j2],
                                     honest_set, total_stake, validators,
                                     lower_bound, upper_bound)
            if result is not None:
                success += 1

    return viable, success


def run_strategy(generator: TurbineTreeGenerator, strategy_name: str,
                 target_frac: float, num_turns: int) -> dict:
    validators = generator.validators
    n = generator.n
    total_stake = generator.total_stake
    select_fn = STRATEGIES[strategy_name]

    byzantine_set = select_fn(validators, n, total_stake, target_frac)
    honest_set = set(range(n)) - byzantine_set
    actual_f = sum(validators[v].stake for v in byzantine_set) / total_stake

    viable_counts = []
    success_counts = []
    for t in range(num_turns):
        v, s = measure_turn(generator, byzantine_set, honest_set,
                            total_stake, validators, actual_f)
        viable_counts.append(v)
        success_counts.append(s)
        if (t + 1) % 5 == 0:
            print(f"    turn {t + 1}/{num_turns}: "
                  f"viable={v}, success={s}")

    mean_viable = statistics.mean(viable_counts)
    mean_success = statistics.mean(success_counts)
    ratio = mean_success / mean_viable if mean_viable > 0 else 0.0

    return {
        "strategy": strategy_name,
        "byzantine_size": len(byzantine_set),
        "actual_f": round(actual_f, 4),
        "mean_viable_pairs": round(mean_viable, 1),
        "std_viable_pairs": round(statistics.stdev(viable_counts), 1) if len(viable_counts) > 1 else 0.0,
        "mean_success_pairs": round(mean_success, 1),
        "std_success_pairs": round(statistics.stdev(success_counts), 1) if len(success_counts) > 1 else 0.0,
        "success_ratio": round(ratio, 4),
        "num_turns": num_turns,
    }


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Compare Byzantine selection strategies via viable pair counts")
    parser.add_argument("--validator-file", type=str,
                        default="solana_validators.json")
    parser.add_argument("--f", type=float, default=0.30,
                        help="Target Byzantine stake fraction")
    parser.add_argument("--num-turns", type=int, default=1000,
                        help="Number of leader turns to average over")
    parser.add_argument("--output-dir", type=str, default="results")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    generator = TurbineTreeGenerator(args.validator_file)

    print(f"\nTarget f = {args.f:.0%}, {args.num_turns} turns per strategy")
    print("=" * 70)

    results = []
    for strategy in ["uniform", "stake_weighted", "top_k"]:
        print(f"\n--- {strategy} ---")
        r = run_strategy(generator, strategy, args.f, args.num_turns)
        print(f"  Byzantine set size:  {r['byzantine_size']}")
        print(f"  Actual f:            {r['actual_f']:.1%}")
        print(f"  Mean viable pairs:   {r['mean_viable_pairs']} (std {r['std_viable_pairs']})")
        print(f"  Mean success pairs:  {r['mean_success_pairs']} (std {r['std_success_pairs']})")
        print(f"  Success ratio:       {r['success_ratio']:.4f}")
        results.append(r)

    # Baseline: theoretical f^2 * 4096
    theoretical = args.f ** 2 * 4096
    print(f"\nTheoretical baseline (f^2 * 4096): {theoretical:.1f}")

    # LaTeX table
    print("\n" + "=" * 70)
    print("LaTeX table draft")
    print("=" * 70)
    print(r"\begin{table}[ht]")
    print(r"\centering")
    print(r"\small")
    print(r"\begin{tabular}{l|cccc}")
    print(r"\toprule")
    print(r"Strategy & $|B|$ & Viable pairs & Success pairs & Success ratio \\")
    print(r"\midrule")
    name_map = {
        "uniform": "Uniform",
        "stake_weighted": "Stake-weighted",
        "top_k": "Top-$k$",
    }
    for r in results:
        print(f"  {name_map[r['strategy']]} & {r['byzantine_size']} & "
              f"{r['mean_viable_pairs']} & {r['mean_success_pairs']} & "
              f"{r['success_ratio']:.3f} \\\\")
    print(r"\bottomrule")
    print(r"\end{tabular}")
    print(r"\caption{Mean number of viable candidate shred pairs per leader turn "
          f"at $f = {int(args.f * 100)}\\%$, averaged over {args.num_turns} turns. "
          r"Relative column is normalized to uniform selection.}")
    print(r"\label{tab:selection-pairs}")
    print(r"\end{table}")

    out = os.path.join(args.output_dir, "selection_compare_results.json")
    with open(out, "w") as fh:
        json.dump({"f": args.f, "num_turns": args.num_turns, "results": results,
                   "theoretical_baseline": theoretical}, fh, indent=2)
    print(f"\nResults saved to {out}")


if __name__ == "__main__":
    main()