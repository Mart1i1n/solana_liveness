#!/usr/bin/env python3
"""
Compute the TRUE first-stable-alignment slot from cluster logs that have
real conf data (tower_confs field). No simulator approximations needed.

For each seed:
  - Parse leader schedule
  - At each H1 vote-gate snapshot (with real confs), compute max_le
  - Walk forward in snapshots; for each, check if target = max_le+1
    is attacker-led AND no future H1 votes will change max_le before reaching target
  - Report first such "stable alignment" slot
"""
import re
import json
from pathlib import Path

H1 = "Bz8byUe5"
H2 = "CsSuUpFW"
ATK = "AqEWUK8p"

NEW_FORK_RE = re.compile(
    r":\s+([A-Za-z0-9]{8})[A-Za-z0-9]+ preparing to create Bank - new fork:(\d+) parent:(\d+)"
)
GATE_WITH_CONF_RE = re.compile(
    rf"vote-gate node={H1}\S+\s+candidate_slot=(\d+).*tower_confs=\[([^\]]*)\].*root=Some\((\d+)\)"
)


def parse_tower_confs(s):
    return [(int(slot), int(conf)) for slot, conf in re.findall(r"\((\d+),\s*(\d+)\)", s)]


def parse(log_path):
    schedule = {}
    snaps = []
    last = None
    with open(log_path) as f:
        for line in f:
            m = NEW_FORK_RE.search(line)
            if m:
                pfx = m.group(1)
                slot = int(m.group(2))
                if pfx == H1:
                    schedule[slot] = "h1"
                elif pfx == H2:
                    schedule[slot] = "h2"
                elif pfx == ATK:
                    schedule[slot] = "attacker"
            m = GATE_WITH_CONF_RE.search(line)
            if m:
                cand = int(m.group(1))
                tower = parse_tower_confs(m.group(2))
                root = int(m.group(3))
                key = (cand, tuple(tower), root)
                if key != last:
                    snaps.append({"cand": cand, "tower": tower, "root": root})
                    last = key
    return schedule, snaps


def max_le(tower):
    chain_a = [(s, c) for s, c in tower if s > 97]
    if not chain_a:
        return 0
    return max(s + (1 << c) for s, c in chain_a)


def find_alignment(schedule, snaps):
    """First stable alignment: walk forward in time. At each moment, H1's
    tower includes all votes H1 has cast so far. For target T to be a real
    alignment, need max_le_at_T < T AND schedule[T]=attacker.

    Use POST-vote snapshots only (where the snap's tower top equals snap.cand,
    meaning H1 just voted on cand). At each, check target = max_le + 1.
    Stability: H1 must not vote at any future slot in (cand, target] —
    i.e. no future vote_slot v with cand < v <= target.
    """
    if not schedule or not snaps:
        return None
    max_obs = max(schedule.keys())

    # Track H1 vote sequence from top-of-chain-A transitions
    h1_vote_slots = []
    last_top = None
    for s in snaps:
        chain_a = [v for v, c in s["tower"] if v > 97]
        if chain_a:
            top = chain_a[-1]
            if top != last_top:
                h1_vote_slots.append(top)
                last_top = top

    # POST-vote snapshots: tower top in chain-A equals snap.cand (H1 just voted on cand)
    for snap in snaps:
        chain_a = [(s, c) for s, c in snap["tower"] if s > 97]
        if not chain_a:
            continue
        if chain_a[-1][0] != snap["cand"]:
            continue  # PRE-vote, skip
        # POST-vote: H1 has just voted on snap.cand; tower includes this vote
        m = max_le(snap["tower"])
        target = m + 1
        if target > max_obs or target <= snap["cand"]:
            continue
        if schedule.get(target) != "attacker":
            continue
        # Stable: no future H1 vote in (snap.cand, target]
        # Future = any vote slot strictly > snap.cand and <= target
        future_h1 = [v for v in h1_vote_slots if v > snap["cand"] and v <= target]
        if not future_h1:
            return {
                "alignment_target": target,
                "current_slot": snap["cand"],
                "max_le": m,
                "tower_chain_a": chain_a,
            }
    return None


def main():
    print(f"{'seed':>4}  {'result':>10}  {'target':>7}  {'max_le':>10}  {'snaps':>6}  schedule_max")
    print("-" * 80)

    truths = {}
    for seed in range(25):
        log = Path(f"validation_logs/seed_{seed}_with_conf.log")
        if not log.exists():
            print(f"  {seed:>4}  {'NO_LOG':>10}")
            continue
        # Check completion
        with open(log) as f:
            done = "test result" in f.read()
        if not done:
            print(f"  {seed:>4}  {'IN_PROGRESS':>10}")
            continue

        schedule, snaps = parse(log)
        align = find_alignment(schedule, snaps)
        max_obs = max(schedule.keys()) if schedule else 0

        if align:
            truths[seed] = align["alignment_target"]
            print(f"  {seed:>4}  {'SUCCESS':>10}  {align['alignment_target']:>7}  {align['max_le']:>10}  {len(snaps):>6}  {max_obs}")
        else:
            truths[seed] = None
            print(f"  {seed:>4}  {'TIMEOUT':>10}  {'-':>7}  {'-':>10}  {len(snaps):>6}  {max_obs}")

    successes = [v for v in truths.values() if v is not None]
    print()
    print(f"  Cluster ground truth: {len(successes)}/{sum(1 for v in truths.values() if v is not None or v is None)} success")
    if successes:
        print(f"  Targets: {sorted(successes)}")

    Path("validation_logs/cluster_truths.json").write_text(json.dumps(truths, indent=2))


if __name__ == "__main__":
    main()
