# Chain Hijack Attack — PoC on Solana

A research proof-of-concept implementing a three-phase liveness-and-hijack
attack against Solana's Turbine + TowerBFT consensus, running on a
3-validator local cluster.

> ⚠️ **Research artifact only.** This code modifies a fork of
> [Anza's Agave](https://github.com/anza-xyz/agave) validator to demonstrate
> a consensus attack in a controlled local environment. It is **not** a
> mainnet exploit, has no responsible-disclosure bypass, and is not
> intended for any production use. Do not run modified validators against
> live networks.

---

## Overview

The attack takes a 3-validator cluster with stake distribution
**Attacker 33% / H1 35% / H2 32%** and runs three phases:

| Phase | Goal | Mechanism |
|-------|------|-----------|
| **Phase 1** | Wedge the cluster into a sibling-split deadlock | Attacker (as leader of slots 96–99) emits two conflicting blocks at slots 98 and 99, both extending slot 97. Routing sends slot 98 only to H1, slot 99 only to H2. Attacker abstains from voting. |
| **Phase 2** | Silently grow `chain C` as a sibling of `chain B` under slot 99 | At every subsequent attacker leader window, the attacker forces the new bank's parent to be the highest attacker-led frozen bank in `subtree(99)`, building a single growing chain alongside H2's chain B. Attacker still abstains. |
| **Phase 3** | Release votes onto `chain C` and hijack fork choice | Attacker switches strategy and votes on the latest `chain C` tip. Combined with H2's vote on slot 99 (which lives inside `subtree(99)`), `subtree(99)` accumulates 65% support — passing the 38% switch-proof threshold. H1 migrates from `chain A` to `chain C`, finalization resumes on `chain C`. |

The end state: both honest validators have rooted on `chain C`, the
attacker-controlled fork — a successful hijack of canonical history.

### Stake & routing layout

```
slot 97 ── shared parent
├── slot 98 (attacker-led, broadcast → H1 only)  → chain A root
│     └── 100, 101, ...                          → chain A (H1, 35%)
└── slot 99 (attacker-led, broadcast → H2 only)  → chain B / chain C root
      ├── 100, 101, 102, 103, 112, ...           → chain B (H2-led, 32%)
      └── 108, 109, 110, 111, 120, ...           → chain C (attacker-led, 33%)
```

### Phase 3 fork-choice math (any honest validator's view)

```
subtree(98) = chain A           = 35% (H1)
subtree(99) = chain B + chain C = 32% (H2) + 33% (attacker) = 65%

65% > SWITCH_FORK_THRESHOLD (38%)
  → H1 switches to subtree(99)

Within subtree(99): chain C 33% > chain B 32%
  → H1 votes on chain C tip

chain C now: 33% + 35% = 68% > finalization threshold (67%)
  → root advances on chain C
```

---

## Current status

| Component | Status |
|-----------|--------|
| Phase 1 — sibling dual-slot deadlock | ✅ Implemented and passing |
| Phase 2 — silent chain C construction | ✅ Implemented and passing |
| Phase 3 — vote release & fork-choice hijack | 🚧 Work in progress |
| End-to-end Phase 1+2+3 hijack | 🚧 Work in progress |

**Phase 1** and **Phase 2** are working: their integration tests pass and
produce the expected block-tree topology (chain A under slot 98, chain B
and a single-lineage chain C both under slot 99).

**Phase 3** — the vote-release step that swings fork choice — is still
being debugged. The attacker successfully votes on the latest chain C
tip when its strategy flips to `vote_chain_c`, but in the current
implementation the honest validators' fork-choice view does not yet
accumulate the 65% `subtree(99)` weight that the math predicts. As a
result H1 keeps treating chain A as its heaviest fork and the
end-to-end hijack does not complete.

The end-to-end test
(`test_chain_hijack_attack_phase1_through_phase3`) is kept in the
repository as a placeholder for the eventual full hijack but is
**currently failing** at the Phase 3 stage. Phases 1 and 2 each have
their own dedicated tests that do pass — see
[Running the attack tests](#running-the-attack-tests).

---

## Repository layout

This is a fork of Agave with targeted modifications. Most of the tree is
upstream code; the attack lives in a small set of files:

```
.
├── core/src/
│   ├── replay_stage.rs                         ← Phase 1 & 2 parent overrides
│   └── consensus/fork_choice.rs                ← VoteOnChainC / Abstain strategies
├── turbine/src/broadcast_stage/
│   └── broadcast_dual_slot_run.rs              ← Phase 1 selective routing
├── poh/src/poh_recorder.rs                     ← Fast-PoH gating
├── local-cluster/tests/
│   └── local_cluster.rs                        ← End-to-end attack tests
└── docs/
    └── chain-hijack-implementation.md          ← Detailed implementation notes
```

> 🛠 **TODO (fill in)**: paste the output of `ls -la` from the repo root
> here, or check that the layout above matches your tree.

All other paths follow the upstream Agave layout — see
[anza-xyz/agave](https://github.com/anza-xyz/agave) for the unmodified
parts.

---

## Prerequisites

This PoC has been verified on **macOS (Apple Silicon)**. Linux likely
works (Agave's normal target) but is untested for these specific
modifications.

Required:

- **Rust toolchain**: as pinned in `rust-toolchain.toml` (upstream Agave's
  pinned version — install via `rustup` if missing).
  > 🛠 **TODO (fill in)**: the exact version, e.g. `1.79.0`.
- **LLVM / libclang**: required by the build for some FFI bindings.
  - macOS: `brew install llvm`
- **Standard build deps**: `cmake`, `protobuf`, `pkg-config`, `openssl`.
  - macOS: `brew install cmake protobuf pkg-config openssl`

### Environment for the build

On macOS the build needs `libclang` on the dynamic-loader path:

```bash
export LIBCLANG_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib
export DYLD_LIBRARY_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib
```

Adjust the version (`21.1.1`) to whatever `brew --prefix llvm` reports.

---

## Build

Standard Cargo build of the workspace:

```bash
cargo build --release
```

> First-time build can take 10–20 minutes on Apple Silicon.

---

## Running the attack tests

There are integration tests under `local-cluster/tests/local_cluster.rs`:

| Test | What it demonstrates | Status | Wall time |
|------|----------------------|--------|-----------|
| `test_phase1_sibling_dual_slot_deadlock` | Phase 1 alone — asserts the deadlock holds | ✅ Passing | ≈ 80 s |
| `test_chain_hijack_phase2_only` | Phase 1 + 2 — asserts chain C topology under slot 99 | ✅ Passing | ≈ 138 s |
| `test_phase1_h1_migrates_to_chain_b_when_attacker_swings` | Lockout behaviour control experiment | ✅ Passing | ≈ 140 s |
| `test_chain_hijack_attack_phase1_through_phase3` | Full three-phase end-to-end hijack | 🚧 WIP — fails at Phase 3 | ≈ 200 s |

### Phase 1 + 2 (the topology demonstration — currently the most complete passing test)

```bash
LIBCLANG_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
DYLD_LIBRARY_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
RUST_LOG=info \
cargo test -p solana-local-cluster --test local_cluster \
  test_chain_hijack_phase2_only -- --nocapture
```

**Expected outcome**: the test passes. The block tree at the end of the
run looks like:

```
slot 97
├── slot 98 (parent=97, H1-led)             ← chain A, ~56 blocks
└── slot 99 (parent=97, H2-led)
    ├── slot 104 → ... (H2-led)             ← chain B, ~56 blocks
    └── slot 108 → 109 → ... → 204+         ← chain C, ~33 attacker blocks
```

Slot 99 has exactly two children — chain B's first H2 block and chain
C's first attacker block — and chain C grows as a single attacker-led
lineage thanks to the Phase 2 parent override. The test asserts the
parent relationships and that all three chains are non-empty. No honest
validator votes on chain C during this phase (attacker abstains, H1
keeps voting on chain A as its heaviest fork, H2 stays stuck on slot 99
by the switch-threshold deadlock from Phase 1), so chain C's
fork-choice weight stays at 0 — but the structural setup for Phase 3
is in place.

### Phase 1 only (deadlock)

```bash
LIBCLANG_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
DYLD_LIBRARY_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
RUST_LOG=info \
cargo test -p solana-local-cluster --test local_cluster \
  test_phase1_sibling_dual_slot_deadlock -- --nocapture
```

**Expected outcome**: H1 votes on slot 98, H2 votes on slot 99, neither
side reaches the 67% finalization threshold or the 38% switch-proof
threshold. The cluster makes no progress for the duration of the test.

### End-to-end Phase 1+2+3 (WIP)

```bash
LIBCLANG_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
DYLD_LIBRARY_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
RUST_LOG=info \
cargo test -p solana-local-cluster --test local_cluster \
  test_chain_hijack_attack_phase1_through_phase3 -- --nocapture
```

**Currently fails** at the Phase 3 stage — see
[Current status](#current-status). Kept in the repository as a target
for the in-progress vote-release work; expect the assertions on H1/H2
root advancement inside `subtree(99)` to fail until Phase 3 is
debugged.

---

## Verifying that each phase fired

The Phase 1 and Phase 2 tests carry assertions on the resulting block
tree (parent relationships, chain non-emptiness) — a passing run proves
the structural attack succeeded. For finer-grained inspection (or for
debugging the Phase 3 work-in-progress), the modified code emits
distinctive log lines:

```bash
# Phase 1 fired — sibling parent override applied at slots 98/99
grep "🆕 Phase 1 sibling" <log>

# Phase 1 fired — broadcast routed to H1 / H2 selectively
grep "🎯 Phase 1 sibling" <log>

# Phase 2 fired — chain C parent override
grep "🆕 Phase 2 chain C" <log>

# Phase 3 fired — attacker voted on chain C
grep "✊ Phase 3 voting on chain C" <log>

# Diagnostic: attacker tried to vote chain C but found no candidate
grep "✊ Phase 3 abstaining" <log>

# Per-validator vote-gate decisions (switch-threshold checks etc.)
grep "🚦 vote-gate" <log>
```

A successful Phase 1+2 run shows: Phase 1 fires at slots 98 and 99,
broadcast routing log fires for both, Phase 2 fires at every attacker
window from slot ~108 onward.

When debugging the Phase 3 work in progress, the `🚦 vote-gate` lines on
H1 are the most informative — they show H1's current
`switch=FailedSwitchThreshold(...)` state and the per-fork weight that
the local fork-choice computed.

### Sample log output — Phase 1 deadlock

A successful Phase 1 run produces vote-gate lines that directly show the
deadlock holding. Excerpt from a real run:

```
[INFO  local_cluster] Stake distribution: Attacker 33%, H1 35%, H2 32%
[INFO  local_cluster] Identifiers: attacker=AqEWUK8p..., H1=Bz8byUe5..., H2=CsSuUpFW...

[INFO  solana_core::consensus::fork_choice]
  🚦 vote-gate node=CsSuUpFW... candidate_slot=151
    | locked_out=false threshold_passed=true propagated=true
    | switch=FailedSwitchThreshold(350, 1000) (can_vote=false)
    | fork_weight=0.350
    | tower_depth=31 tower=[..., 96, 97, 99]
    | root=Some(67)
```

Reading this line:

- `node=CsSuUpFW...` is **H2**. Its `tower` ends at slot **99** — i.e.
  H2 successfully voted on `b_2` during Phase 1, as expected.
- `candidate_slot=151` is a slot on **chain A** (the H1-led extension of
  slot 98). H2's local fork choice picks chain A as the heaviest fork
  (chain A has H1's 35%, chain B has only H2's own 32%) and wants to
  switch to it.
- `switch=FailedSwitchThreshold(350, 1000)` says chain A's accumulated
  weight is **350 / 1000 = 35%** — which is H1's stake alone. The
  protocol requires ≥ **38%** on the conflicting fork before a validator
  can switch.
- Result: `can_vote=false`. H2 is stuck on slot 99, unable to switch to
  chain A, exactly as the deadlock construction predicts.

H1 produces no symmetric "failed switch" line, because chain A is the
heaviest fork in H1's local view — H1 simply keeps voting on chain A
and never tries to switch. The deadlock is therefore asymmetric: H1
extends chain A unilaterally while H2 sits frozen on slot 99. Neither
chain reaches the 67% finalization threshold, so no block is finalized
on either side — the liveness failure that the attack targets.

---

## Configuration (environment variables)

The attack is parameterised via env vars, mostly so the same code can run
the deadlock-only and full-hijack variants:

| Env var | Default | Purpose |
|---------|---------|---------|
| `SOLANA_FORK_TARGET_SLOT` | required | Strategy activates once `heaviest_bank.slot >= this` (use `96` for Phase 1) |
| `SOLANA_FORKING_STRATEGY` | required | One of `abstain`, `vote_chain_b`, `vote_chain_c`, `vote_n1`, `vote_n2` |
| `SOLANA_FORK_PHASE1_SLOT_A` | `98` | First sibling slot (chain A root) |
| `SOLANA_FORK_PHASE1_SLOT_B` | `99` | Second sibling slot (chain B / C root) |
| `SOLANA_FORK_PHASE1_PARENT_SLOT` | `97` | Common parent for both sibling slots |
| `SOLANA_FORK_PHASE2_MIN_SLOT` | `100` | Phase 2 trigger fires for attacker leader slots ≥ this |
| `SOLANA_FORK_PHASE2_PARENT_SLOT` | `99` | Chain C root |
| `SOLANA_FORK_ABSTAIN_LOCK_FORK` | unset | If set to slot `N`, abstain pins `reset_bank` to the highest attacker-led frozen bank in `descendants[&N]` (or `N` itself). Anchors attacker's PoH to `subtree(N)`. |
| `SOLANA_FORK_FAST_POH` | unset | If `1`, PoH `tick()` skips the real-time spin (CPU-speed ticks). Lets the attacker catch up across slot gaps in milliseconds. |
| `SOLANA_FORK_CHAIN_C_ROOT` | `98` | `VoteOnChainC` scans `descendants[&this]` |
| `SOLANA_FORK_CHAIN_B_ROOT` | `98` | `VoteOnChainB` scans `descendants[&this]` |

The integration tests set these directly.

---

## Implementation summary

A condensed map of the changes — full details in
[`docs/chain-hijack-implementation.md`](docs/chain-hijack-implementation.md).

### `core/src/replay_stage.rs`

Adds a parent-override cascade to `maybe_start_leader`:

1. **Phase 1 sibling override** — when attacker is leader of slot 98 or
   99, parent is forced to slot 97 instead of the natural chain tip.
2. **Phase 2 chain C override** — for attacker leader slots ≥ 100, parent
   is forced to the highest attacker-led frozen bank in `subtree(99)`,
   producing a single growing chain C lineage.
3. **Propagation-check bypass** for the attacker — slot 99 has only 32%
   propagation by design (it was routed to H2 only); without the bypass
   the standard `check_propagation_for_start_leader` would block the
   attacker from producing any subsequent block.

### `core/src/consensus/fork_choice.rs`

Adds two attacker strategies:

- **`Abstain`** — attacker doesn't vote; if `SOLANA_FORK_ABSTAIN_LOCK_FORK`
  is set, `reset_bank` is pinned to the highest attacker-led frozen bank
  in that subtree, anchoring PoH to `subtree(99)`.
- **`VoteOnChainC`** — attacker scans `descendants[&CHAIN_C_ROOT]` for
  the highest-slot frozen bank where `collector_id == attacker AND slot >
  last_voted`, and votes on it.

### `turbine/src/broadcast_stage/broadcast_dual_slot_run.rs`

Phase 1 selective broadcast: when attacker is leader of slot 98 or 99,
shreds for slot 98 are sent only to Group A (H1), shreds for slot 99 only
to Group B (H2). All other slots broadcast normally.

### `poh/src/poh_recorder.rs`

- `tick()`'s real-time spin is gated by `SOLANA_FORK_FAST_POH=1`. Lets
  the attacker catch up across the ~9-slot gaps between leader windows in
  milliseconds rather than seconds.
- `abstain` no longer extends grace ticks — abstain is a voting concept,
  not a production concept; the attacker still needs to produce chain C
  blocks.

### `local-cluster/tests/local_cluster.rs`

The three integration tests, plus a leader schedule that places the
attacker at slots 96–99 (Phase 1) and at every third window thereafter
(rotation `[H1, H2, attacker]`).

> 🛠 **TODO (fill in)**: where the test loads the attacker keypair from.
> The hardcoded attacker pubkey is
> `AqEWUK8pdsfY2CTrBQLGS8w8ndMeuFcDpCkFwWaicaLL`; document the matching
> keypair file path or generation step here so others can reproduce.

---

## Known limitations

1. **Single attacker pubkey is hardcoded** in
   `broadcast_dual_slot_run.rs`. Running with a different attacker
   identity requires editing that constant (and re-running the keypair
   generation step). A future cleanup would route this through the
   existing env-var configuration.

2. **Propagation-check bypass is global for the attacker.** An honest
   validator with the same role would not have this short-circuit. This
   is fine for a controlled PoC but means the same code can't be dropped
   onto an honest node without modification.

3. **PoH catch-up is bounded by `MAX_PROCESSING_AGE`.** The chain C
   block-to-block gap of ~9 slots requires ~576 catch-up ticks per block
   (handled cheaply with `FAST_POH=1`), but the gap can't exceed ~150
   slots without invalidating `recent_blockhash`.

4. **`SOLANA_FORK_ABSTAIN_LOCK_FORK` interacts with PoH-reset
   deduplication.** `replay_stage` only calls `reset_poh_recorder` when
   `reset_bank.last_blockhash()` changes, so repeated lock-fork selection
   of the same root slot only resets PoH once. The Phase 2 parent
   override decouples block production from PoH state, so this is benign
   in the current design — but worth knowing if you change the strategy.

5. **3-validator cluster**, not mainnet-scale. The attack is constructed
   for the cleanest possible demonstration of the consensus mechanics;
   scaling-related concerns (Turbine fanout, gossip lag, repair
   pressure) are deliberately out of scope for this artifact.

---

## License

This repository inherits Agave's Apache-2.0 license. See
[`LICENSE`](LICENSE).