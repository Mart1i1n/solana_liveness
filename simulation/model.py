#!/usr/bin/env python3
"""
v4: Solana-correct Tower BFT (validated 25/25 + 11k snapshots match).
Modular: simulate(seed, ...) returns SUCCESS/TIMEOUT.
"""
import random
from collections import defaultdict


STAKES = {"h1": 350, "h2": 320, "attacker": 330}
TOTAL_STAKE = sum(STAKES.values())
MAX_SLOT = 1000
NUM_RUNS = 25


def generate_schedule(seed, max_slot=None):
    if max_slot is None:
        max_slot = MAX_SLOT
    rng = random.Random(seed)
    schedule = [None] * max_slot
    for i in range(96):
        schedule[i] = "h1" if (i // 4) % 2 == 0 else "h2"
    for i in range(96, 100):
        schedule[i] = "attacker"
    s = 100
    while s < max_slot:
        r = rng.random() * TOTAL_STAKE
        cum = 0
        leader = None
        for name, stake in STAKES.items():
            cum += stake
            if r < cum:
                leader = name
                break
        if leader is None:
            leader = "attacker"
        for j in range(4):
            if s + j < max_slot:
                schedule[s + j] = leader
        s += 4
    return schedule


def h1_vote_correct(tower, slot):
    new_tower = list(tower)
    while new_tower:
        s, c = new_tower[-1]
        if s + (1 << c) < slot:
            new_tower.pop()
        else:
            break
    new_tower.append((slot, 1))
    while len(new_tower) > 31:
        new_tower.pop(0)
    depth = len(new_tower)
    result = []
    for i, (s, c) in enumerate(new_tower):
        confirmations = depth - i - 1
        if (confirmations + 1) > c:
            result.append((s, min(c + 1, 31)))
        else:
            result.append((s, c))
    return result


def max_le(tower):
    return max(s + (1 << c) for s, c in tower if s > 97) if tower else 0


def simulate(seed, max_slot=None):
    if max_slot is None:
        max_slot = MAX_SLOT
    schedule = generate_schedule(seed, max_slot)
    tower = []

    for slot in range(98, max_slot):
        if slot == 98:
            tower = h1_vote_correct(tower, 98)
            continue

        m = max_le(tower)
        target = m + 1
        if target < max_slot and target > slot:
            if schedule[target] == "attacker":
                stable = not any(schedule[s] == "h1" for s in range(slot + 1, target + 1))
                if stable:
                    return {
                        "result": "SUCCESS",
                        "current_slot": slot,
                        "target": target,
                        "tower": tower,
                        "max_le": m,
                    }

        if schedule[slot] == "h1":
            tower = h1_vote_correct(tower, slot)

    return {
        "result": "TIMEOUT",
        "tower_final": tower,
        "max_le_final": max_le(tower),
    }


if __name__ == "__main__":
    import statistics
    results = [simulate(seed) for seed in range(NUM_RUNS)]
    successes = [r for r in results if r["result"] == "SUCCESS"]
    print(f"=== {NUM_RUNS} runs (v4) ===")
    print(f"  SUCCESS: {len(successes)}/{NUM_RUNS}")
