# =============================================================================
# Chain Hijack Attack — patched Solana cluster build
#
# Build context: ../source (the Solana fork containing the attack patches)
# Output:        /usr/local/bin/run_attack
# =============================================================================

# ---------- Stage 1: builder ----------
FROM rust:1.79 AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
        libclang-dev \
        libssl-dev \
        pkg-config \
        protobuf-compiler \
        cmake \
        clang \
        build-essential \
        libudev-dev \
    && rm -rf /var/lib/apt/lists/*

ENV LIBCLANG_PATH=/usr/lib/llvm-14/lib

WORKDIR /solana
COPY . .

RUN cargo build --release --bin run_attack

# ---------- Stage 2: runtime ----------
FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        libssl3 \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /solana/target/release/run_attack /usr/local/bin/run_attack

ENV RUST_LOG=info,\
solana_core::replay_stage=info,\
solana_core::consensus::fork_choice=info,\
solana_turbine::broadcast_stage::broadcast_dual_slot_run=info,\
solana_local_cluster=info,\
local_cluster=info

ENTRYPOINT ["/usr/local/bin/run_attack"]
