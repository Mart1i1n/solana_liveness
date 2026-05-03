"""
Monte Carlo Simulation for Turbine Deadlock Attack Feasibility

Runs both two-chain and three-chain attack simulations using the
TurbineTreeGenerator to produce Turbine trees from real validator data.

Usage:
    python monte_carlo_sim.py --validator-file solana_validators.json \
                              --num-draws 100 \
                              --pairs-per-draw 1000 \
                              --turns-per-draw 100

Outputs:
    results/two_chain_results.json
    results/three_chain_results.json
"""

import argparse
import json
import os
import random
import time
from dataclasses import dataclass, field, asdict
from typing import List, Set, Dict, Tuple, Optional

from turbine_tree_generator import TurbineTreeGenerator, TurbineTree, Validator


# ============================================================
# Data structures
# ============================================================

@dataclass
class PartitionResult:
    """Result of a single partition attempt."""
    success: bool
    w_h1: float = 0.0   # stake fraction of H1
    w_h2: float = 0.0   # stake fraction of H2
    w_r: float = 0.0     # stake fraction of R (two-chain) or H3 (three-chain)


@dataclass
class DrawResult:
    """Results for one Byzantine draw."""
    draw_id: int
    num_byzantine: int
    byzantine_stake_frac: float
    byzantine_roots_per_slot: float

    # per-pair trials
    pair_trials: int = 0
    pair_successes: int = 0

    # per-turn trials
    turn_trials: int = 0
    turn_successes: int = 0
    candidates_per_turn: float = 0.0

    # partition outcome distributions (from successful pairs)
    w_h1_list: List[float] = field(default_factory=list)
    w_h2_list: List[float] = field(default_factory=list)
    w_r_list: List[float] = field(default_factory=list)

    # bribery cost tracking (three-chain only)
    # For each turn: number of successful pairs, and min root stake sum (in SOL)
    successful_pairs_per_turn: List[int] = field(default_factory=list)
    min_root_stake_per_turn: List[float] = field(default_factory=list)


# ============================================================
# Joint Subtree Selection Algorithm (Algorithm 1)
# ============================================================

def extract_layer1_subtrees(tree: TurbineTree, honest_set: Set[int],
                            total_stake: int, validators: List[Validator]
                            ) -> List[Tuple[int, Set[int], float]]:
    """
    Extract Layer-1 subtrees from a Turbine tree, keeping only honest validators.
    
    Returns:
        List of (layer1_position, honest_validator_indices, stake_fraction)
    """
    subtrees = []
    for child in tree.layer1_children:
        # Get honest validators in this subtree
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
    """
    Count how many opposite-tree subtrees would be broken by selecting
    this subtree (i.e., contain at least one overlapping validator).
    """
    cost = 0
    for _, opp_validators, _ in opposite_subtrees:
        if subtree_validators & opp_validators:
            cost += 1
    return cost


def joint_selection(tree1: TurbineTree, tree2: TurbineTree,
                    honest_set: Set[int], total_stake: int,
                    validators: List[Validator],
                    lower_bound: float, upper_bound: float
                    ) -> Optional[PartitionResult]:
    """
    Joint Subtree Selection Algorithm (Algorithm 1 from the paper).
    
    Greedily assigns subtrees to H1 and H2, alternating sides.
    After both sides reach lower_bound, continues adding subtrees
    to maximize w1 + w2 (minimizing R / H3). Returns the partition
    with the largest w1 + w2 among all valid snapshots.
    
    Args:
        tree1, tree2: The two Turbine trees for the biased shreds.
        honest_set: Set of honest validator indices.
        total_stake: Total stake across all validators.
        validators: List of Validator objects.
        lower_bound: Minimum stake fraction for each partition (e.g., 0.29).
        upper_bound: Maximum stake fraction for each partition (e.g., 0.38).
    
    Returns:
        PartitionResult if a valid partition is found, None otherwise.
    """
    EPSILON = 0.1

    # Extract Layer-1 subtrees
    s1 = extract_layer1_subtrees(tree1, honest_set, total_stake, validators)
    s2 = extract_layer1_subtrees(tree2, honest_set, total_stake, validators)

    h1_validators: Set[int] = set()
    h2_validators: Set[int] = set()
    w1 = 0.0
    w2 = 0.0

    best_result: Optional[PartitionResult] = None

    def try_record():
        """Record current partition if it satisfies the deadlock condition."""
        nonlocal best_result
        if w1 >= lower_bound and w2 >= lower_bound:
            assigned = h1_validators | h2_validators
            remaining = honest_set - assigned
            w_r = sum(validators[v].stake for v in remaining) / total_stake
            current = PartitionResult(success=True, w_h1=w1, w_h2=w2, w_r=w_r)
            if best_result is None or (w1 + w2) > (best_result.w_h1 + best_result.w_h2):
                best_result = current

    def pick_and_add(side_subtrees, opp_subtrees, side_validators, w_side):
        """Pick the best subtree from one side, add it, update state.
        Returns (new_w_side, success). success=False means no subtree fits."""
        if not side_subtrees:
            return w_side, False

        # Score all available subtrees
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

        # Remove broken subtrees from opposite side
        opp_subtrees[:] = [(p, v, s) for p, v, s in opp_subtrees if not (v & vals)]

        return w_side, True

    # Main loop: keep adding subtrees until neither side can grow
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
                # Force switch to other side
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

    return best_result


# ============================================================
# Two-Chain Attack Simulation
# ============================================================

def run_two_chain_simulation(generator: TurbineTreeGenerator,
                             num_draws: int,
                             pairs_per_draw: int,
                             turns_per_draw: int) -> List[DrawResult]:
    """
    Two-chain attack: adversary controls ~1/3 stake.
    Both biased shred roots must be Byzantine.
    Deadlock condition: 29% <= w(H1), w(H2) < 38%.
    """
    print("\n" + "=" * 70)
    print("TWO-CHAIN ATTACK SIMULATION")
    print("=" * 70)

    validators = generator.validators
    n = generator.n
    total_stake = generator.total_stake
    results = []

    for draw in range(num_draws):
        t_start = time.time()

        # Randomly select Byzantine validators until ~1/3 stake
        indices = list(range(n))
        random.shuffle(indices)
        byzantine_set: Set[int] = set()
        byz_stake = 0
        for idx in indices:
            if byz_stake / total_stake >= 1 / 3 - 0.005:
                break
            byzantine_set.add(idx)
            byz_stake += validators[idx].stake
        honest_set = set(range(n)) - byzantine_set

        byz_frac = byz_stake / total_stake

        # Generate trees for a random slot
        slot = random.randint(100000, 999999)
        trees = generator.generate_block_trees(slot, num_shreds=64)

        # Count Byzantine roots per slot
        byz_roots = sum(1 for t in trees if t.root_node.validator_idx in byzantine_set)

        dr = DrawResult(
            draw_id=draw,
            num_byzantine=len(byzantine_set),
            byzantine_stake_frac=byz_frac,
            byzantine_roots_per_slot=byz_roots
        )

        # --- Per-pair trials ---
        # Only count pairs where both roots are Byzantine
        pair_tested = 0
        for _ in range(pairs_per_draw):
            j1, j2 = random.sample(range(64), 2)
            t1, t2 = trees[j1], trees[j2]

            # Both roots must be Byzantine
            if (t1.root_node.validator_idx not in byzantine_set or
                    t2.root_node.validator_idx not in byzantine_set):
                continue

            pair_tested += 1
            result = joint_selection(t1, t2, honest_set, total_stake,
                                    validators, 0.29, 0.38)
            if result and result.success:
                dr.pair_successes += 1
                dr.w_h1_list.append(result.w_h1)
                dr.w_h2_list.append(result.w_h2)
                dr.w_r_list.append(result.w_r)

        dr.pair_trials = pair_tested

        # --- Per-turn trials ---
        dr.turn_trials = turns_per_draw
        for turn in range(turns_per_draw):
            # Generate fresh trees for a new slot
            turn_slot = random.randint(100000, 999999)
            turn_trees = generator.generate_block_trees(turn_slot, num_shreds=64)

            # Find all candidate pairs where both roots are Byzantine
            byz_shreds = [i for i in range(64)
                          if turn_trees[i].root_node.validator_idx in byzantine_set]
            candidates = [(i, j) for i in byz_shreds for j in byz_shreds if i != j]
            dr.candidates_per_turn += len(candidates)

            turn_success = False
            for j1, j2 in candidates:
                result = joint_selection(turn_trees[j1], turn_trees[j2],
                                        honest_set, total_stake,
                                        validators, 0.29, 0.38)
                if result and result.success:
                    turn_success = True
                    break  # One success is enough for the turn

            if turn_success:
                dr.turn_successes += 1

        dr.candidates_per_turn /= max(turns_per_draw, 1)
        elapsed = time.time() - t_start

        pair_rate = (dr.pair_successes / max(dr.pair_trials, 1)) * 100
        turn_rate = (dr.turn_successes / max(dr.turn_trials, 1)) * 100
        print(f"  Draw {draw + 1}/{num_draws}: "
              f"byz={byz_frac:.1%}, roots={byz_roots}, "
              f"pair={pair_rate:.1f}%, turn={turn_rate:.1f}%, "
              f"time={elapsed:.1f}s")

        results.append(dr)

    return results


# ============================================================
# Three-Chain Attack Simulation
# ============================================================

def run_three_chain_simulation(generator: TurbineTreeGenerator,
                                num_draws: int,
                                pairs_per_draw: int,
                                turns_per_draw: int) -> List[DrawResult]:
    """
    Three-chain attack: adversary controls ~1% stake (single leader).
    Biased shred roots can be ANY validator (bribed).
    Deadlock condition: w(H1) < 38%, w(H2) < 38%, w(H1)+w(H2) > 62%.
    """
    print("\n" + "=" * 70)
    print("THREE-CHAIN ATTACK SIMULATION")
    print("=" * 70)

    validators = generator.validators
    n = generator.n
    total_stake = generator.total_stake
    results = []

    for draw in range(num_draws):
        t_start = time.time()

        # Adversary controls only ~1% stake (single leader + negligible)
        indices = list(range(n))
        random.shuffle(indices)
        byzantine_set: Set[int] = set()
        byz_stake = 0
        for idx in indices:
            if byz_stake / total_stake >= 0.01:
                break
            byzantine_set.add(idx)
            byz_stake += validators[idx].stake
        # For three-chain, honest set excludes only the Byzantine leader
        honest_set = set(range(n)) - byzantine_set

        byz_frac = byz_stake / total_stake

        # Generate trees for two consecutive slots
        slot = random.randint(100000, 999999)
        trees_t = generator.generate_block_trees(slot, num_shreds=64)
        trees_t1 = generator.generate_block_trees(slot + 1, num_shreds=64)

        dr = DrawResult(
            draw_id=draw,
            num_byzantine=len(byzantine_set),
            byzantine_stake_frac=byz_frac,
            byzantine_roots_per_slot=0  # not relevant for three-chain
        )

        # --- Per-pair trials ---
        # Any pair of (shred from slot t, shred from slot t+1) is a candidate
        dr.pair_trials = pairs_per_draw
        for _ in range(pairs_per_draw):
            j1 = random.randint(0, 63)
            j2 = random.randint(0, 63)
            t1 = trees_t[j1]
            t2 = trees_t1[j2]

            # Three-chain deadlock: w(H1)<38%, w(H2)<38%, w(H1)+w(H2)>62%
            # We use lower_bound=0.32 to help ensure the sum > 62%
            # Then check the sum constraint explicitly
            result = joint_selection(t1, t2, honest_set, total_stake,
                                    validators, 0.32, 0.38)
            if result and result.success:
                if result.w_h1 + result.w_h2 > 0.62:
                    dr.pair_successes += 1
                    dr.w_h1_list.append(result.w_h1)
                    dr.w_h2_list.append(result.w_h2)
                    dr.w_r_list.append(result.w_r)  # This is w(H3)

        # --- Per-turn trials ---
        dr.turn_trials = turns_per_draw
        for turn in range(turns_per_draw):
            turn_slot = random.randint(100000, 999999)
            tt = generator.generate_block_trees(turn_slot, num_shreds=64)
            tt1 = generator.generate_block_trees(turn_slot + 1, num_shreds=64)

            # Scan ALL 64x64 = 4096 candidate pairs
            dr.candidates_per_turn += 4096
            turn_success_count = 0
            turn_min_root_stake = float('inf')

            for j1 in range(64):
                for j2 in range(64):
                    result = joint_selection(tt[j1], tt1[j2],
                                            honest_set, total_stake,
                                            validators, 0.32, 0.38)
                    if result and result.success:
                        if result.w_h1 + result.w_h2 > 0.62:
                            turn_success_count += 1
                            # Compute root stake sum in SOL (lamports -> SOL)
                            root1_stake = validators[tt[j1].root_node.validator_idx].stake / 1e9
                            root2_stake = validators[tt1[j2].root_node.validator_idx].stake / 1e9
                            root_sum = root1_stake + root2_stake
                            if root_sum < turn_min_root_stake:
                                turn_min_root_stake = root_sum

            if turn_success_count > 0:
                dr.turn_successes += 1
                dr.successful_pairs_per_turn.append(turn_success_count)
                dr.min_root_stake_per_turn.append(turn_min_root_stake)

        dr.candidates_per_turn /= max(turns_per_draw, 1)
        elapsed = time.time() - t_start

        pair_rate = (dr.pair_successes / max(dr.pair_trials, 1)) * 100
        turn_rate = (dr.turn_successes / max(dr.turn_trials, 1)) * 100
        print(f"  Draw {draw + 1}/{num_draws}: "
              f"byz={byz_frac:.1%}, "
              f"pair={pair_rate:.1f}%, turn={turn_rate:.1f}%, "
              f"time={elapsed:.1f}s")

        results.append(dr)

    return results


# ============================================================
# Summary and Output
# ============================================================

def compute_boxplot_stats(values: List[float]) -> Dict:
    """Compute boxplot statistics (for TikZ boxplot prepared)."""
    if not values:
        return {}
    s = sorted(values)
    n = len(s)
    q1_idx = n // 4
    q3_idx = 3 * n // 4
    return {
        "min": round(s[0] * 100, 1),
        "q1": round(s[q1_idx] * 100, 1),
        "median": round(s[n // 2] * 100, 1),
        "q3": round(s[q3_idx] * 100, 1),
        "max": round(s[-1] * 100, 1),
        "mean": round(sum(s) / n * 100, 1),
        "count": n
    }


def print_summary(label: str, results: List[DrawResult]):
    """Print summary statistics across all draws."""
    print(f"\n{'=' * 70}")
    print(f"SUMMARY: {label}")
    print(f"{'=' * 70}")

    all_w_h1 = []
    all_w_h2 = []
    all_w_r = []
    total_pair_trials = 0
    total_pair_successes = 0
    total_turn_trials = 0
    total_turn_successes = 0
    total_candidates = 0.0

    for dr in results:
        all_w_h1.extend(dr.w_h1_list)
        all_w_h2.extend(dr.w_h2_list)
        all_w_r.extend(dr.w_r_list)
        total_pair_trials += dr.pair_trials
        total_pair_successes += dr.pair_successes
        total_turn_trials += dr.turn_trials
        total_turn_successes += dr.turn_successes
        total_candidates += dr.candidates_per_turn

    avg_byz_frac = sum(dr.byzantine_stake_frac for dr in results) / len(results)
    avg_byz_roots = sum(dr.byzantine_roots_per_slot for dr in results) / len(results)
    avg_candidates = total_candidates / len(results)

    print(f"  Draws: {len(results)}")
    print(f"  Avg Byzantine stake: {avg_byz_frac:.1%}")
    print(f"  Avg Byzantine roots/slot: {avg_byz_roots:.1f}")
    print(f"  Avg candidates/turn: {avg_candidates:.0f}")
    print()

    pair_rate = total_pair_successes / max(total_pair_trials, 1) * 100
    turn_rate = total_turn_successes / max(total_turn_trials, 1) * 100
    print(f"  Per-pair success rate: {pair_rate:.1f}%")
    print(f"  Per-turn success rate: {turn_rate:.1f}%")
    print()

    h1_stats = compute_boxplot_stats(all_w_h1)
    h2_stats = compute_boxplot_stats(all_w_h2)
    r_stats = compute_boxplot_stats(all_w_r)

    print(f"  w(H1) boxplot: {h1_stats}")
    print(f"  w(H2) boxplot: {h2_stats}")
    print(f"  w(R/H3) boxplot: {r_stats}")

    # Print TikZ-ready boxplot data
    print(f"\n  --- TikZ boxplot prepared data ---")
    for name, stats in [("H1", h1_stats), ("H2", h2_stats), ("R/H3", r_stats)]:
        if stats:
            print(f"  % {name}: median {stats['median']}, "
                  f"q1 {stats['q1']}, q3 {stats['q3']}, "
                  f"min {stats['min']}, max {stats['max']}")
            print(f"  \\addplot+[boxplot prepared={{")
            print(f"      lower whisker={stats['min']},")
            print(f"      lower quartile={stats['q1']},")
            print(f"      median={stats['median']},")
            print(f"      upper quartile={stats['q3']},")
            print(f"      upper whisker={stats['max']}")
            print(f"  }}, mark=*, mark options={{scale=0.5}}] coordinates {{}};")
            print()

    # Bribery cost stats (from three-chain turn trials)
    all_successful_pairs = []
    all_min_root_stakes = []
    for dr in results:
        all_successful_pairs.extend(dr.successful_pairs_per_turn)
        all_min_root_stakes.extend(dr.min_root_stake_per_turn)

    bribery_stats = {}
    if all_successful_pairs:
        avg_success_pairs = sum(all_successful_pairs) / len(all_successful_pairs)
        min_success_pairs = min(all_successful_pairs)
        max_success_pairs = max(all_successful_pairs)
        avg_min_stake = sum(all_min_root_stakes) / len(all_min_root_stakes)
        global_min_stake = min(all_min_root_stakes)
        global_max_min_stake = max(all_min_root_stakes)

        print(f"\n  --- Bribery Cost Analysis ---")
        print(f"  Successful pairs per turn: "
              f"avg={avg_success_pairs:.0f}, "
              f"min={min_success_pairs}, max={max_success_pairs}")
        print(f"  Min root stake sum per turn (SOL): "
              f"avg={avg_min_stake:,.0f}, "
              f"min={global_min_stake:,.0f}, max={global_max_min_stake:,.0f}")

        bribery_stats = {
            "successful_pairs_per_turn_avg": avg_success_pairs,
            "successful_pairs_per_turn_min": min_success_pairs,
            "successful_pairs_per_turn_max": max_success_pairs,
            "min_root_stake_sol_avg": avg_min_stake,
            "min_root_stake_sol_min": global_min_stake,
            "min_root_stake_sol_max": global_max_min_stake,
        }

    return {
        "label": label,
        "num_draws": len(results),
        "avg_byzantine_stake": avg_byz_frac,
        "avg_byzantine_roots_per_slot": avg_byz_roots,
        "avg_candidates_per_turn": avg_candidates,
        "per_pair_success_rate": pair_rate,
        "per_turn_success_rate": turn_rate,
        "w_h1": h1_stats,
        "w_h2": h2_stats,
        "w_r_or_h3": r_stats,
        "bribery_cost": bribery_stats,
    }


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Monte Carlo simulation for Turbine deadlock attack")
    parser.add_argument("--validator-file", type=str,
                        default="solana_validators.json",
                        help="Path to validator JSON file")
    parser.add_argument("--attack", type=str, default="both",
                        choices=["two", "three", "both"],
                        help="Which attack to simulate: two, three, or both")
    parser.add_argument("--num-draws", type=int, default=10,
                        help="Number of independent Byzantine draws")
    parser.add_argument("--pairs-per-draw", type=int, default=200,
                        help="Per-pair trials per draw")
    parser.add_argument("--turns-per-draw", type=int, default=10,
                        help="Per-turn trials per draw")
    parser.add_argument("--output-dir", type=str, default="results",
                        help="Output directory for results")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)

    # Initialize generator
    generator = TurbineTreeGenerator(args.validator_file)

    output = {
        "config": {
            "validator_file": args.validator_file,
            "attack": args.attack,
            "num_draws": args.num_draws,
            "pairs_per_draw": args.pairs_per_draw,
            "turns_per_draw": args.turns_per_draw,
            "num_validators": generator.n,
            "total_stake": generator.total_stake,
            "fanout": generator.FANOUT,
        },
    }

    if args.attack in ("two", "both"):
        two_chain_results = run_two_chain_simulation(
            generator, args.num_draws, args.pairs_per_draw, args.turns_per_draw)
        output["two_chain"] = print_summary("TWO-CHAIN ATTACK", two_chain_results)

    if args.attack in ("three", "both"):
        three_chain_results = run_three_chain_simulation(
            generator, args.num_draws, args.pairs_per_draw, args.turns_per_draw)
        output["three_chain"] = print_summary("THREE-CHAIN ATTACK", three_chain_results)

    output_path = os.path.join(args.output_dir, "simulation_results.json")
    with open(output_path, "w") as f:
        json.dump(output, f, indent=2)
    print(f"\nResults saved to {output_path}")


if __name__ == "__main__":
    main()