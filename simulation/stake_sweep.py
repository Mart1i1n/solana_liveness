"""
Stake Sweep Simulation for Two-Chain Attack

Sweeps Byzantine stake fraction f from 5% to 33% and measures the
per-turn success rate of the two-chain attack at each level.
Produces data for Figure fig:stake-sweep.

Usage:
    python stake_sweep.py --validator-file solana_validators.json \
                          --num-draws 10 \
                          --turns-per-draw 50

Outputs:
    results/stake_sweep_results.json
    (also prints TikZ coordinate data to stdout)
"""

import argparse
import json
import os
import random
import time
from dataclasses import dataclass, field
from typing import List, Set, Tuple, Optional

from turbine_tree_generator import TurbineTreeGenerator, TurbineTree, Validator


# ============================================================
# Joint Subtree Selection Algorithm (from monte_carlo_sim.py)
# ============================================================

def extract_layer1_subtrees(tree: TurbineTree, honest_set: Set[int],
                            total_stake: int, validators: List[Validator]
                            ) -> List[Tuple[int, Set[int], float]]:
    subtrees = []
    for child in tree.layer1_children:
        honest_in_subtree = child.subtree_nodes & honest_set
        if not honest_in_subtree:
            continue
        stake = sum(validators[v].stake for v in honest_in_subtree)
        stake_frac = stake / total_stake
        subtrees.append((child.position, honest_in_subtree, stake_frac))
    return subtrees


def compute_cross_tree_cost(subtree_validators: Set[int],
                            opposite_subtrees: List[Tuple[int, Set[int], float]]
                            ) -> int:
    cost = 0
    for _, opp_validators, _ in opposite_subtrees:
        if subtree_validators & opp_validators:
            cost += 1
    return cost


def joint_selection(tree1: TurbineTree, tree2: TurbineTree,
                    honest_set: Set[int], total_stake: int,
                    validators: List[Validator],
                    lower_bound: float, upper_bound: float
                    ) -> Optional[Tuple[float, float, float]]:
    """
    Returns (w_h1, w_h2, w_r) if a valid partition is found, None otherwise.
    """
    EPSILON = 0.1

    s1 = extract_layer1_subtrees(tree1, honest_set, total_stake, validators)
    s2 = extract_layer1_subtrees(tree2, honest_set, total_stake, validators)

    h1_validators: Set[int] = set()
    h2_validators: Set[int] = set()
    w1 = 0.0
    w2 = 0.0

    best = None  # (w1, w2, w_r)

    def try_record():
        nonlocal best
        if w1 >= lower_bound and w2 >= lower_bound:
            remaining = honest_set - h1_validators - h2_validators
            w_r = sum(validators[v].stake for v in remaining) / total_stake
            if best is None or (w1 + w2) > (best[0] + best[1]):
                best = (w1, w2, w_r)

    def pick_and_add(side_subtrees, opp_subtrees, side_validators, w_side):
        if not side_subtrees:
            return w_side, False

        best_idx = -1
        best_score = -1.0
        for i, (pos, vals, stake_frac) in enumerate(side_subtrees):
            if w_side + stake_frac > upper_bound:
                continue
            cost = compute_cross_tree_cost(vals, opp_subtrees)
            score = stake_frac / (cost + EPSILON)
            if score > best_score:
                best_score = score
                best_idx = i

        if best_idx == -1:
            return w_side, False

        pos, vals, stake_frac = side_subtrees[best_idx]
        side_validators |= vals
        w_side += stake_frac
        side_subtrees.pop(best_idx)
        opp_subtrees[:] = [(p, v, s) for p, v, s in opp_subtrees if not (v & vals)]

        return w_side, True

    stalled_count = 0
    while stalled_count < 2:
        if w1 <= w2:
            new_w1, ok = pick_and_add(s1, s2, h1_validators, w1)
            if ok:
                w1 = new_w1
                stalled_count = 0
                try_record()
            else:
                stalled_count += 1
                new_w2, ok2 = pick_and_add(s2, s1, h2_validators, w2)
                if ok2:
                    w2 = new_w2
                    stalled_count = 0
                    try_record()
                else:
                    stalled_count += 1
        else:
            new_w2, ok = pick_and_add(s2, s1, h2_validators, w2)
            if ok:
                w2 = new_w2
                stalled_count = 0
                try_record()
            else:
                stalled_count += 1
                new_w1, ok1 = pick_and_add(s1, s2, h1_validators, w1)
                if ok1:
                    w1 = new_w1
                    stalled_count = 0
                    try_record()
                else:
                    stalled_count += 1

    return best


# ============================================================
# Stake Sweep
# ============================================================

def select_byzantine(validators: List[Validator], n: int, total_stake: int,
                     target_frac: float) -> Set[int]:
    """Select random Byzantine validators until combined stake reaches target_frac."""
    indices = list(range(n))
    random.shuffle(indices)
    byzantine_set: Set[int] = set()
    byz_stake = 0
    for idx in indices:
        if byz_stake / total_stake >= target_frac - 0.005:
            break
        byzantine_set.add(idx)
        byz_stake += validators[idx].stake
    return byzantine_set


def run_turn_trial(generator: TurbineTreeGenerator,
                   honest_set: Set[int], byzantine_set: Set[int],
                   total_stake: int, validators: List[Validator],
                   lower_bound: float, upper_bound: float) -> bool:
    """
    Run one per-turn trial for the two-chain attack.
    Generate trees for two consecutive slots, search all candidate pairs
    where both roots are Byzantine.
    Returns True if at least one valid partition is found.
    """
    slot = random.randint(100000, 999999)
    trees_t = generator.generate_block_trees(slot, num_shreds=64)
    trees_t1 = generator.generate_block_trees(slot + 1, num_shreds=64)

    # Find shred indices with Byzantine roots in each slot
    byz_shreds_t = [i for i in range(64)
                    if trees_t[i].root_node.validator_idx in byzantine_set]
    byz_shreds_t1 = [i for i in range(64)
                     if trees_t1[i].root_node.validator_idx in byzantine_set]

    # Candidate pairs: one from slot t, one from slot t+1
    for j1 in byz_shreds_t:
        for j2 in byz_shreds_t1:
            result = joint_selection(trees_t[j1], trees_t1[j2],
                                    honest_set, total_stake,
                                    validators, lower_bound, upper_bound)
            if result is not None:
                return True
    return False


def stake_sweep(generator: TurbineTreeGenerator,
                stake_fractions: List[float],
                num_draws: int,
                turns_per_draw: int) -> List[dict]:
    """
    For each Byzantine stake fraction f, run multiple draws and per-turn trials.
    Returns list of {f, per_turn_success_rate, ...} dicts.
    """
    validators = generator.validators
    n = generator.n
    total_stake = generator.total_stake
    results = []

    for f in stake_fractions:
        print(f"\n--- f = {f:.0%} ---")

        # Compute the deadlock condition bounds as function of f
        # H1 + H2 = 1 - f (all honest stake joins one of two chains)
        # Both < 38%, so lower bound = (1-f) - 38%
        lower_bound = (1 - f) - 0.38
        upper_bound = 0.38

        # Check if partition is theoretically feasible
        if lower_bound >= upper_bound:
            print(f"  Partition infeasible: lower bound {lower_bound:.1%} >= upper bound {upper_bound:.1%}")
            results.append({
                "f": f,
                "f_pct": round(f * 100, 1),
                "per_turn_success_rate": 0.0,
                "theoretically_feasible": False,
                "lower_bound": round(lower_bound * 100, 1),
                "num_draws": num_draws,
                "turns_per_draw": turns_per_draw,
            })
            continue

        total_turn_trials = 0
        total_turn_successes = 0

        for draw in range(num_draws):
            byzantine_set = select_byzantine(validators, n, total_stake, f)
            honest_set = set(range(n)) - byzantine_set
            actual_f = sum(validators[v].stake for v in byzantine_set) / total_stake

            draw_successes = 0
            for _ in range(turns_per_draw):
                if run_turn_trial(generator, honest_set, byzantine_set,
                                  total_stake, validators,
                                  lower_bound, upper_bound):
                    draw_successes += 1

            total_turn_trials += turns_per_draw
            total_turn_successes += draw_successes

            draw_rate = draw_successes / turns_per_draw * 100
            print(f"  Draw {draw + 1}/{num_draws}: "
                  f"actual_f={actual_f:.1%}, "
                  f"turn_success={draw_rate:.0f}%")

        success_rate = total_turn_successes / total_turn_trials * 100

        results.append({
            "f": f,
            "f_pct": round(f * 100, 1),
            "per_turn_success_rate": round(success_rate, 1),
            "theoretically_feasible": True,
            "lower_bound": round(lower_bound * 100, 1),
            "num_draws": num_draws,
            "turns_per_draw": turns_per_draw,
        })

        print(f"  => Per-turn success rate: {success_rate:.1f}%")

    return results


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Stake sweep for two-chain attack feasibility")
    parser.add_argument("--validator-file", type=str,
                        default="solana_validators.json",
                        help="Path to validator JSON file")
    parser.add_argument("--num-draws", type=int, default=10,
                        help="Number of independent Byzantine draws per stake level")
    parser.add_argument("--turns-per-draw", type=int, default=50,
                        help="Per-turn trials per draw")
    parser.add_argument("--output-dir", type=str, default="results",
                        help="Output directory")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)

    generator = TurbineTreeGenerator(args.validator_file)

    # Sweep from 5% to 33%
    stake_fractions = [0.05, 0.10, 0.15, 0.20, 0.22, 0.24,
                       0.25, 0.26, 0.27, 0.28, 0.29, 0.30, 0.33]

    results = stake_sweep(generator, stake_fractions,
                          args.num_draws, args.turns_per_draw)

    # Print TikZ coordinates
    print("\n" + "=" * 70)
    print("TikZ coordinates for fig:stake-sweep")
    print("=" * 70)
    coords = " ".join(f"({r['f_pct']}, {r['per_turn_success_rate']})"
                      for r in results)
    print(f"\\addplot[blue!70!black, solid, mark=*, mark size=2] coordinates {{")
    print(f"    {coords}")
    print(f"}};")

    # Save results
    output_path = os.path.join(args.output_dir, "stake_sweep_results.json")
    with open(output_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nResults saved to {output_path}")


if __name__ == "__main__":
    main()