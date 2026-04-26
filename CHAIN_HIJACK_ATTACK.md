# Chain Hijack Attack — Implementation Notes

This document describes the §5 chain-hijack attack implementation against
this Solana fork. The attack runs in three phases against a 3-validator
local cluster (attacker 33% / H1 35% / H2 32%):

- **Phase 1** wedges the cluster into a sibling-split deadlock at slots 98/99.
- **Phase 2** silently grows chain C as a sibling of chain B under slot 99.
- **Phase 3** flips attacker's strategy to vote on chain C, swinging fork
  choice so honest validators migrate to subtree(99).

Test command:
```
LIBCLANG_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
DYLD_LIBRARY_PATH=/opt/homebrew/Cellar/llvm/21.1.1/lib \
RUST_LOG=info \
cargo test -p solana-local-cluster --test local_cluster \
  test_chain_hijack_attack_phase1_through_phase3 -- --nocapture
```
≈ 200 s. Currently passes; both H1 and H2 roots advance from ~95 to ~300+
(full hijack — both honest validators converge on chain C / subtree(99)).

## Stake & routing layout

```
slot 97 ── shared parent
├── slot 98 (attacker-led, broadcast → H1 only)  → chain A root
│     └── 100, 101, ...                          → chain A (H1, 35%)
└── slot 99 (attacker-led, broadcast → H2 only)  → chain B / chain C root
      ├── 100, 101, 102, 103, 112, ...           → chain B (H2-led, 32%)
      └── 108, 109, 110, 111, 120, ...           → chain C (attacker-led, 33%)
```

Routing is intentionally arranged so the **smaller-weight honest validator
(H2)** receives slot 99. Because attacker's PoH naturally tracks slot 99
after producing both siblings, anchoring chain C under slot 99 means
attacker's PoH state already aligns with the chain-C root subtree.

Phase 3 fork-choice math (in any honest validator's view):
- subtree(98) = chain A = 35% (H1)
- subtree(99) = chain B + chain C = 32% (H2) + 33% (attacker) = 65%
- 65% > `SWITCH_FORK_THRESHOLD` (38%) → H1 switches to subtree(99)
- Within subtree(99): chain C 33% > chain B 32% → H1 votes on chain C tip
- chain C now has 33% + 35% = 68% > finalize threshold (67%) → root advances

## Phases

### Phase 1 — sibling dual-slot deadlock

attacker is leader of slots 96–99. For slots 98 and 99:

1. `replay_stage::maybe_start_leader` forces the parent of both slots to
   `phase1_dual_parent_slot()` (default 97), making them siblings rather
   than a chain.
2. `BroadcastDualSlotRun::transmit` routes shreds:
   - slot 98 → Group A (H1) only
   - slot 99 → Group B (H2) only

Result: H1 votes on slot 98, H2 votes on slot 99, attacker abstains
(`SOLANA_FORKING_STRATEGY=abstain`). Neither side reaches the 67%
finalization threshold; switch-proof checks (38% required) also fail
because each side has only 35% / 32% support.

### Phase 2 — chain C creation (parent override)

attacker continues to abstain. For each attacker leader window at
slot ≥ `phase2_min_slot()` (default 100):

1. `should_perform_phase2_attack` triggers in `maybe_start_leader`.
2. The new bank's parent is forced to **the highest attacker-led frozen
   bank in `subtree(chain_c_root)`** (default subtree of slot 99). If no
   such bank exists yet, parent = chain C root (slot 99).
3. The block is broadcast normally (no withholding).

This keeps chain C as a single growing lineage:
99 → 108 → 109 → 110 → 111 → 120 → 121 → ...

Honest validators see chain C blocks via normal Turbine but won't vote on
them (H1 locked on chain A, H2 locked on chain B, attacker abstains).
chain C subtree weight stays at **0** during Phase 2.

A small bypass is needed in `maybe_start_leader`: the standard
`check_propagation_for_start_leader` would block attacker after slot 99
(slot 99 was deliberately routed to H2 only — propagation = 32%, below
threshold). The bypass `is_fork_attacker(my_pubkey)` short-circuits this
check for the attacker.

### Phase 3 — release (strategy switch)

1. attacker's strategy switches: `SOLANA_FORKING_STRATEGY=vote_chain_c`.
2. `VoteOnChainC` scans `descendants[&SOLANA_FORK_CHAIN_C_ROOT]`
   (default 99), filters by `is_frozen() && collector_id == attacker
   && slot > last_voted`, votes on the highest match.
3. attacker's vote injects 33% onto chain C → subtree(99) becomes
   65% in everyone's view → H1 fails to keep its switch-threshold hold
   on chain A → H1 migrates to subtree(99) → chain C wins the
   within-subtree fork choice (33% > 32%) → chain C reaches 68%
   finalization threshold.

## Files modified

### `core/src/replay_stage.rs`

| Symbol | Purpose |
|--------|---------|
| `phase1_dual_slot_a/b()`, `phase1_dual_parent_slot()` | Configurable Phase 1 sibling slots (default 98, 99, 97) |
| `should_force_phase1_dual_parent` | True for attacker at slot 98 or 99 |
| `phase2_min_slot()`, `phase2_root_parent_slot()` | Phase 2 config (default 100, 99) |
| `should_perform_phase2_attack` | True for attacker at slot ≥ phase2_min_slot |
| `bank_descends_from(slot, ancestor, &bank_forks)` | Helper to filter for chain-C-subtree banks |
| `PHASE2_LATEST_CHAIN_C_SLOT` | Tracker (currently informational; parent selection scans bank_forks at trigger time) |
| `reset_phase2_state()` | Clears PHASE2 tracker between test rounds |
| `set_fork_attacker` / `is_fork_attacker` / `clear_fork_attacker` | Attacker identity registry |

In `maybe_start_leader`, the override cascade is:
1. `should_force_phase1_dual_parent` → parent = `phase1_dual_parent_slot()`
2. `should_perform_phase2_attack` → parent = highest attacker-led frozen bank in `subtree(chain_c_root)`, or `chain_c_root` itself
3. (legacy fork attack — untouched)

The propagation check is bypassed when `is_fork_attacker(my_pubkey)` is
true (otherwise slot 99's 32%-only propagation would block all
subsequent attacker leader windows).

### `core/src/consensus/fork_choice.rs`

Strategy enum:
```rust
pub enum ForkingStrategy {
    VoteForN1, VoteForN2, Abstain,
    VoteOnChainC,  // Phase 3
    VoteOnChainB,  // lockout-experiment test
}
```

`Abstain` reads `SOLANA_FORK_ABSTAIN_LOCK_FORK=<root_slot>`: the
`reset_bank` is pinned to the highest attacker-led frozen bank in
`descendants[&root_slot]` (or `root_slot` itself as bootstrap). For the
hijack test this is set to 99 so attacker's PoH continues to track
subtree(99) when no leader is active.

`VoteOnChainC` scans `descendants[&SOLANA_FORK_CHAIN_C_ROOT]` (default
99) for the highest-slot frozen bank with `collector_id == attacker AND
slot > last_voted`. Diagnostic log when no candidate is found.

`select_vote_and_reset_forks` now takes `bank_forks: &RwLock<BankForks>`
so the new strategies can scan the subtree.

### `poh/src/poh_recorder.rs`

Two changes:

1. `tick()`'s real-time spin loop is gated by `SOLANA_FORK_FAST_POH=1`.
   When set, the spin is skipped — PoH ticks at CPU speed instead of
   ~6.25 ms/tick. Lets attacker's PoH catch up many slots in milliseconds.
2. `can_skip_grace_ticks` and the leader-window grace tick sizing — the
   `abstain` strategy branches that previously extended grace ticks
   (preventing block production) are now no-ops. `abstain` is purely a
   voting concept; production must continue so the attacker can broadcast
   chain C blocks.

### `turbine/src/broadcast_stage/broadcast_dual_slot_run.rs`

Phase 1 routing only — no withhold/release machinery (removed).

`should_intercept_slot(slot, keypair)` returns true for attacker at
slot 98 or 99. The transmit loop routes:
- slot 98 → Group A (H1) only
- slot 99 → Group B (H2) only
- other slots → normal broadcast

Hardcoded attacker pubkey:
`AqEWUK8pdsfY2CTrBQLGS8w8ndMeuFcDpCkFwWaicaLL` (matches the keypair the
test injects).

### `local-cluster/tests/local_cluster.rs`

Three tests:

| Test | Purpose | Wall time |
|------|---------|-----------|
| `test_chain_hijack_attack_phase1_through_phase3` | Full three-phase end-to-end | ~200 s |
| `test_phase1_sibling_dual_slot_deadlock` | Phase 1 only; asserts deadlock | ~80 s |
| `test_phase1_h1_migrates_to_chain_b_when_attacker_swings` | Lockout experiment | ~140 s |

The leader schedule (used for hijack + sibling tests):

```text
slots   0– 95  : alternating H1/H2 (12 windows each)
slots  96– 99  : attacker          (Phase 1 dual-slot)
slots 100–...  : rotation [H1, H2, attacker]
```

This guarantees attacker is leader of windows 27, 30, 33, 36, ... (one
in every three after Phase 1).

## Env-var surface

| Env var | Default | Purpose |
|---------|---------|---------|
| `SOLANA_FORK_TARGET_SLOT` | required | Strategy activates at heaviest_bank.slot ≥ this value (96 for Phase 1) |
| `SOLANA_FORKING_STRATEGY` | required | `abstain` / `vote_chain_b` / `vote_chain_c` (also `vote_n1` / `vote_n2`) |
| `SOLANA_FORK_PHASE1_SLOT_A` | 98 | First sibling slot |
| `SOLANA_FORK_PHASE1_SLOT_B` | 99 | Second sibling slot |
| `SOLANA_FORK_PHASE1_PARENT_SLOT` | 97 | Common parent for both siblings |
| `SOLANA_FORK_PHASE2_MIN_SLOT` | 100 | Phase 2 trigger fires for attacker leader slots ≥ this |
| `SOLANA_FORK_PHASE2_PARENT_SLOT` | 99 | chain C root |
| `SOLANA_FORK_ABSTAIN_LOCK_FORK` | unset | If set to slot N, abstain pins reset_bank to highest attacker-led frozen bank in `descendants[&N]` (or N itself). Anchors attacker's PoH. |
| `SOLANA_FORK_FAST_POH` | unset | If `1`, PoH `tick()` skips the real-time spin (CPU-speed ticks) |
| `SOLANA_FORK_CHAIN_C_ROOT` | 98 | VoteOnChainC scans `descendants[&this]` |
| `SOLANA_FORK_CHAIN_B_ROOT` | 98 | VoteOnChainB scans `descendants[&this]` |

## Known caveats

1. **Propagation check bypass** is needed because Phase 1 deliberately
   gives slot 99 only 32% propagation. The bypass is global for the
   attacker; an honest validator with the same role would not have this
   short-circuit.
2. **PoH catch-up cost**: each chain C block has parent ~9 slots back
   (gap between attacker's leader windows). With `FAST_POH=1` producer
   side computes ~576 catch-up ticks in milliseconds; receiver side
   verifies hash-chain validity (CPU-bound, also fast). Bounded for
   gaps up to ~150 slots (`MAX_PROCESSING_AGE` constraint on
   `recent_blockhash`).
3. **`SOLANA_FORK_ABSTAIN_LOCK_FORK` interacts with PoH reset
   deduplication**: `replay_stage` only calls `reset_poh_recorder` when
   `reset_bank.last_blockhash()` changes. If lock_fork repeatedly
   selects the same root slot, PoH only resets once and then ticks
   forward freely — this is fine for the current design (Phase 2 parent
   override decouples block production from PoH state).

## Useful log greps

```bash
grep "🆕 Phase 1 sibling"               # Phase 1 parent override fires
grep "🎯 Phase 1 sibling"               # Broadcast routing fires
grep "🆕 Phase 2 chain C"               # Phase 2 parent override fires
grep "✊ Phase 3 voting on chain C"      # Attacker voted on chain C
grep "✊ Phase 3 abstaining"             # Diagnostic for vote_chain_c misses
grep "🚫 Fork attacker.*abstains"        # Abstain reset_bank choice
grep "🚦 vote-gate"                      # Per-validator vote consideration
```
