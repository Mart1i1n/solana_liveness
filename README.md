# Breaking Liveness of Solana — Artifact

Reproduction artifact for the paper *Breaking Liveness of Solana*.

## Layout

    .
    ├── start.sh         one-command end-to-end execution
    ├── docker/          Docker build context
    ├── source/          patched Solana validator
    └── simulation/      analytical model and Monte Carlo tools

## Requirements

- Docker 20.10+
- ~6 GB free disk
- ~10 minutes (first run, includes build)

## Reproduce

    ./start.sh

Default adversary PoH speedup is κ=4. Override with `KAPPA`:

    KAPPA=10 ./start.sh

## Simulation

    cd simulation
    pip install -r requirements.txt

### Tower-BFT model and Phase 3 trigger

| File | Purpose |
| ---- | ------- |
| `model.py` | Solana-faithful Tower BFT vote / lockout model; provides `h1_vote_correct`, `max_le`, `generate_schedule`, and a `simulate(seed)` driver that reports first stable H1-alignment slot. |
| `monte_carlo.py` | Position-aware empirical H1 vote model fit to 25 cluster runs; used for large-κ and stake-sweep predictions of Phase 3 trigger probability. |
| `extract_ground_truth.py` | Parses cluster log and emits per-seed JSON with the leader schedule, H1 vote events, and the true first-stable-alignment slot. Input for `validate.py`. |
| `validate.py` | At every H1 vote-gate snapshot, checks that `model.py`'s tower state matches the cluster's real stored confirmations exactly. |

### Mainnet-scale attack feasibility

| File | Purpose |
| ---- | ------- |
| `fetch_solana_validators.py` | Pulls live validator stake distribution from a Solana RPC endpoint into `solana_validators.json`. |
| `turbine_tree_generator.py` | Reconstructs Solana's Turbine broadcast tree from real validator data. |
| `selection_compare.py` | Compares three adversarial shred-pair selection strategies and counts viable candidate pairs per leader turn. |

### Stake sweeps

| File | Purpose |
| ---- | ------- |
| `stake_sweep.py` | Sweeps Byzantine stake fraction f ∈ [0.05, 0.33] and reports per-turn two-chain attack success rate. |
| `sim_mainnet.py` | End-to-end Monte Carlo combining `turbine_tree_generator` with the two-chain attack driver. |
