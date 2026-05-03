#!/usr/bin/env python3
"""
End-to-end validation: at every H1 vote-gate snapshot in the cluster log
(with the new tower_confs field), check whether v4 sim's tower state matches
exactly the cluster's real stored confs.

If 100% match across all snapshots and all vote events, v4 is verified equal
to Solana's actual tower BFT for our scenario.
"""
import re
import sys
from pathlib import Path

H1 = "Bz8byUe5"
H2 = "CsSuUpFW"
ATK = "AqEWUK8p"

NEW_FORK_RE = re.compile(
    r":\s+([A-Za-z0-9]{8})[A-Za-z0-9]+ preparing to create Bank - new fork:(\d+) parent:(\d+)"
)
# new format with tower_confs=[(slot, conf), ...]
GATE_WITH_CONF_RE = re.compile(
    rf"vote-gate node={H1}\S+\s+candidate_slot=(\d+).*tower_confs=\[([^\]]*)\].*root=Some\((\d+)\)"
)

# Use v4's h1_vote logic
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


def parse_tower_confs(s):
    """Parse '(72, 31), (73, 30), ...' into list of (slot, conf)."""
    pairs = re.findall(r"\((\d+),\s*(\d+)\)", s)
    return [(int(s), int(c)) for s, c in pairs]


def validate(log_path):
    """Replay vote sequence through v4 sim, compare each chain-A part with
    the cluster's real chain-A part (with confs)."""
    sim_tower = []
    last_top = None
    snapshots_compared = 0
    snapshots_matched = 0
    first_mismatch = None
    last_match_state = None

    with open(log_path) as f:
        for line in f:
            m = GATE_WITH_CONF_RE.search(line)
            if not m:
                continue
            cluster_tower_confs = parse_tower_confs(m.group(2))
            cluster_chain_a = [(s, c) for s, c in cluster_tower_confs if s > 97]
            if not cluster_chain_a:
                continue

            # Detect new vote — top of chain-A changed
            top_slot = cluster_chain_a[-1][0]
            if top_slot != last_top:
                # H1 just voted on top_slot
                sim_tower = h1_vote_correct(sim_tower, top_slot)
                last_top = top_slot

            sim_chain_a = [(s, c) for s, c in sim_tower if s > 97]

            snapshots_compared += 1
            if sim_chain_a == cluster_chain_a:
                snapshots_matched += 1
                last_match_state = sim_chain_a
            else:
                if first_mismatch is None:
                    first_mismatch = {
                        "candidate": int(m.group(1)),
                        "cluster": cluster_chain_a,
                        "sim": sim_chain_a,
                        "last_match": last_match_state,
                    }

    return {
        "compared": snapshots_compared,
        "matched": snapshots_matched,
        "first_mismatch": first_mismatch,
    }


def main():
    for seed in [1, 3]:
        log = Path(f"validation_logs/seed_{seed}_with_conf.log")
        if not log.exists():
            print(f"⏳ seed {seed}: log not yet ready")
            continue
        print(f"\n=== seed {seed} validation ===")
        r = validate(log)
        pct = r["matched"] / max(1, r["compared"]) * 100
        print(f"  Snapshots compared: {r['compared']}")
        print(f"  Exact match (sim chain_a + confs == cluster chain_a + confs): {r['matched']} ({pct:.1f}%)")
        if r["first_mismatch"]:
            fm = r["first_mismatch"]
            print(f"  ✗ First mismatch at cand={fm['candidate']}:")
            print(f"      cluster: {fm['cluster']}")
            print(f"      sim:     {fm['sim']}")
            print(f"      last_match before this: {fm['last_match']}")
        else:
            print(f"  ✅ ALL snapshots match — v4 sim ≡ Solana for this seed")


if __name__ == "__main__":
    main()
