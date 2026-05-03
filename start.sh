#!/bin/bash
# Breaking Liveness of Solana — one-command artifact reproduction.
#
# Builds the patched Solana cluster (in source/) and executes the three-phase
# fork attack end-to-end.
#
# Default adversary PoH speedup κ=4. Override:
#   KAPPA=10 ./start.sh
set -e
cd "$(dirname "$0")"

KAPPA=${KAPPA:-4}

echo "==> Building (this may take several minutes)..."
docker build -t chain-hijack-artifact -f docker/Dockerfile source/

echo ""
echo "==> Executing chain hijack attack (κ=${KAPPA})..."
echo ""

docker run --rm -e SOLANA_FORK_POH_SPEEDUP="${KAPPA}" chain-hijack-artifact
