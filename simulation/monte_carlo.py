#!/usr/bin/env python3
"""
v6: Position-aware H1 vote model.

Key insight: H1's vote count per 4-slot window depends on its POSITION within
a consecutive H1-leader run:
  - 1st window of a run: ~3.53 votes avg (mostly VVVV)
  - 2nd window: ~1.71 votes avg (mostly V..V or single-position)
  - 3rd+ window: ~1.7-2 votes avg

Empirical patterns extracted from 25 cluster runs (1921 H1 windows total).
"""
import re
import random
import statistics
from pathlib import Path
from collections import defaultdict, Counter

H1_PFX = "Bz8byUe5"
H2_PFX = "CsSuUpFW"
ATK_PFX = "AqEWUK8p"

NEW_FORK_RE = re.compile(
    r":\s+([A-Za-z0-9]{8})[A-Za-z0-9]+ preparing to create Bank - new fork:(\d+) parent:(\d+)"
)
GATE_RE = re.compile(
    rf"vote-gate node={H1_PFX}\S+\s+candidate_slot=(\d+).*tower_confs=\[([^\]]*)\].*root=Some\((\d+)\)"
)


def extract(log_path):
    schedule = {}
    votes = []
    last_top = None
    with open(log_path) as f:
        for line in f:
            m = NEW_FORK_RE.search(line)
            if m:
                pfx = m.group(1)
                slot = int(m.group(2))
                if pfx == H1_PFX: schedule[slot] = "h1"
                elif pfx == H2_PFX: schedule[slot] = "h2"
                elif pfx == ATK_PFX: schedule[slot] = "attacker"
            m = GATE_RE.search(line)
            if m:
                pairs = re.findall(r"\((\d+),\s*(\d+)\)", m.group(2))
                tower = [(int(s), int(c)) for s, c in pairs]
                chain_a = [s for s, c in tower if s > 97]
                if chain_a:
                    top = chain_a[-1]
                    if top != last_top:
                        votes.append(top)
                        last_top = top
    return schedule, votes


def build_position_aware_model():
    """Returns dict: position_in_run -> list of voted-position-tuples (sampled)."""
    by_pos = defaultdict(list)
    for seed in range(25):
        log = Path(f"validation_logs/seed_{seed}_with_conf.log")
        if not log.exists():
            continue
        schedule, votes = extract(log)
        voted = set(votes)
        slots = sorted(s for s in schedule if 100 <= s)
        i = 0
        while i < len(slots):
            if schedule[slots[i]] == "h1":
                j = i
                while j < len(slots) and schedule[slots[j]] == "h1" and (j == i or slots[j] == slots[j - 1] + 1):
                    j += 1
                run_slots = slots[i:j]
                for w_idx in range(0, len(run_slots), 4):
                    window = run_slots[w_idx:w_idx + 4]
                    if len(window) == 4:
                        positions = tuple(p for p, s in enumerate(window) if s in voted)
                        by_pos[w_idx // 4].append(positions)
                i = j
            else:
                i += 1
    return by_pos


# Cap at position 5 — beyond, fall back to position 5 distribution
MODEL = build_position_aware_model()
MAX_POS = max(MODEL.keys()) if MODEL else 0
print(f"Model built: positions 0..{MAX_POS}, sample sizes:", {k: len(v) for k, v in sorted(MODEL.items())})


def sample_window_pattern(rng, position_in_run):
    """Return tuple of voted positions within a 4-slot window."""
    pool_pos = min(position_in_run, MAX_POS)
    while pool_pos > 0 and not MODEL.get(pool_pos):
        pool_pos -= 1
    return rng.choice(MODEL[pool_pos])


# Reuse v4 tower math
import sys
sys.path.insert(0, ".")
from model import h1_vote_correct, max_le, generate_schedule


def simulate(seed, max_slot=2000):
    schedule = generate_schedule(seed, max_slot)
    rng_votes = random.Random(seed + 999_999)

    # Pre-compute H1's actual vote slots, accounting for position-in-run
    h1_will_vote = {98}  # initial Phase 1 vote
    s = 100
    while s < max_slot:
        if schedule[s] == "h1":
            # find run length
            run_start = s
            while s < max_slot and schedule[s] == "h1":
                s += 1
            run_end = s
            # group into 4-slot windows
            wpos = 0
            t = run_start
            while t + 4 <= run_end:
                positions = sample_window_pattern(rng_votes, wpos)
                for p in positions:
                    if t + p < max_slot:
                        h1_will_vote.add(t + p)
                t += 4
                wpos += 1
            # leftover slots (< 4): treat all as voted (no data on partial)
            while t < run_end:
                h1_will_vote.add(t)
                t += 1
        else:
            s += 1

    tower = []
    for slot in range(98, max_slot):
        m = max_le(tower)
        target = m + 1
        if target < max_slot and target > slot:
            if schedule[target] == "attacker":
                future_h1 = any(s in h1_will_vote for s in range(slot + 1, target + 1))
                if not future_h1:
                    return {
                        "result": "SUCCESS",
                        "current_slot": slot,
                        "target": target,
                        "max_le": m,
                    }
        if slot in h1_will_vote:
            tower = h1_vote_correct(tower, slot)

    return {"result": "TIMEOUT", "max_le_final": max_le(tower)}


def main():
    NUM = 1000
    print(f"\n=== v6 (position-aware), {NUM} runs, max_slot=2000 ===")
    results = [simulate(seed) for seed in range(NUM)]
    successes = [r for r in results if r["result"] == "SUCCESS"]
    timeouts = [r for r in results if r["result"] == "TIMEOUT"]
    print(f"  SUCCESS: {len(successes)}/{NUM} ({len(successes)/NUM*100:.1f}%)")
    print(f"  TIMEOUT: {len(timeouts)}/{NUM} ({len(timeouts)/NUM*100:.1f}%)")
    if successes:
        targets = sorted(s["target"] for s in successes)
        print(f"  Target stats: min={targets[0]} max={targets[-1]} median={targets[len(targets)//2]} mean={statistics.mean(targets):.0f}")
        print(f"  Histogram:")
        for lo, hi in [(101, 102), (103, 110), (111, 130), (131, 200), (201, 500), (501, 1000), (1001, 2000)]:
            c = sum(1 for t in targets if lo <= t <= hi)
            bar = "█" * (c * 50 // max(1, len(successes)))
            print(f"    {lo:>4}..{hi:<4}: {c:>4}  {bar}")


if __name__ == "__main__":
    main()
