"""
Solana Turbine Tree Generator

Standalone tool that builds a Turbine broadcast tree from a real validator
stake distribution.

Usage:
    generator = TurbineTreeGenerator('solana_validators.json')
    trees = generator.generate_block_trees(slot=100000, num_shreds=64)

    tree = trees[0]
    print(f"Shred 0 tree:")
    print(f"  Root: {tree.root_node}")
    print(f"  Layer 1 children: {tree.layer1_children}")
"""

import hashlib
import json
from dataclasses import dataclass
from typing import List, Set, Dict, Tuple
from Crypto.Cipher import ChaCha20


@dataclass
class Validator:
    """A single Solana validator."""
    pubkey: str
    stake: int

    def __hash__(self):
        return hash(self.pubkey)

    def __eq__(self, other):
        return self.pubkey == other.pubkey


@dataclass
class TreeNode:
    """A node in the Turbine tree."""
    position: int                # position in the permutation
    validator_idx: int           # index into the validator list
    validator: Validator         # validator object
    children: List[int]          # positions of direct children
    subtree_nodes: Set[int]      # validator indices in this subtree


@dataclass
class TurbineTree:
    """Full Turbine tree for a single shred."""
    shred_index: int             # shred index (0-63)
    slot: int                    # slot number
    seed: bytes                  # weighted-shuffle seed

    # Tree structure
    permutation: List[int]       # permutation produced by weighted shuffle
    nodes: Dict[int, TreeNode]   # position -> TreeNode

    # Convenience accessors
    root_node: TreeNode          # root (position 0)
    layer1_children: List[TreeNode]  # all children of root

    def get_node_at_position(self, position: int) -> TreeNode:
        """Return the node at `position`, or None."""
        return self.nodes.get(position)

    def get_subtree(self, position: int) -> Set[int]:
        """Return the set of validator indices in the subtree rooted at `position`."""
        node = self.nodes.get(position)
        if node:
            return node.subtree_nodes
        return set()

    def get_layer1_subtrees(self) -> List[Set[int]]:
        """Return the subtrees rooted at every Layer 1 child."""
        return [child.subtree_nodes for child in self.layer1_children]


class TurbineTreeGenerator:
    """Generates Solana Turbine broadcast trees from a stake distribution."""

    def __init__(self, validator_file: str, fanout: int = 200):
        """
        Args:
            validator_file: path to a validator JSON file (pubkey + stake).
            fanout: Turbine fanout (default 200).
        """
        self.FANOUT = fanout
        self.validators = self._load_validators(validator_file)
        self.n = len(self.validators)
        self.total_stake = sum(v.stake for v in self.validators)

        print(f"Turbine tree generator initialized:")
        print(f"  validators:    {self.n}")
        print(f"  total stake:   {self.total_stake / 1e9:.2f} SOL")
        print(f"  FANOUT:        {self.FANOUT}")
        print(f"  Layer 1 size:  {min(self.FANOUT, self.n)}")

    def _load_validators(self, filename: str) -> List[Validator]:
        """Load validators from a JSON file produced by `fetch_solana_validators.py`."""
        with open(filename, 'r') as f:
            data = json.load(f)

        validators = []
        for v in data['validators']:
            validators.append(Validator(
                pubkey=v['pubkey'],
                stake=v['stake']
            ))

        return validators

    def weighted_shuffle(self, seed: bytes) -> List[int]:
        """
        Solana's weighted shuffle.

        Uses ChaCha20 as a PRNG and shuffles validators by stake weight; high
        stake => earlier position with higher probability.

        Args:
            seed: 32 random bytes.

        Returns:
            A permutation of validator indices (0..n-1).
        """
        indices = list(range(self.n))
        weights = [v.stake for v in self.validators]

        cipher = ChaCha20.new(key=seed[:32], nonce=b'\x00'*8)

        def next_u64():
            return int.from_bytes(cipher.encrypt(b'\x00'*8), 'little')

        for i in range(self.n):
            # Total weight of remaining (unplaced) validators.
            total = sum(weights[indices[j]] for j in range(i, self.n))

            if total == 0:
                # Tail with zero residual weight: random shuffle.
                remaining = indices[i:]
                import random
                random.shuffle(remaining)
                indices[i:] = remaining
                break

            r = next_u64() % total
            cumsum = 0
            for j in range(i, self.n):
                cumsum += weights[indices[j]]
                if r < cumsum:
                    pos = j - i
                    break

            indices[i], indices[i + pos] = indices[i + pos], indices[i]

        return indices

    def compute_children(self, position: int) -> List[int]:
        """
        Compute children positions for a node.

        Each non-leaf node has up to FANOUT children, laid out by Solana's
        Turbine indexing scheme.

        Args:
            position: position of the parent in the permutation.

        Returns:
            List of child positions.
        """
        if position == 0:
            # Root's children are positions 1..FANOUT.
            offset = 0
        else:
            offset = (position - 1) % self.FANOUT

        anchor = position - offset
        start = anchor * self.FANOUT + offset + 1
        step = 1 if position == 0 else self.FANOUT

        children = []
        for i in range(self.FANOUT):
            child_pos = start + i * step
            if child_pos < self.n:
                children.append(child_pos)

        return children

    def build_tree(self, shred_index: int, slot: int, data: bytes = b'') -> TurbineTree:
        """
        Build the Turbine tree for a single shred.

        Args:
            shred_index: shred index (0-63).
            slot: slot number.
            data: optional shred bytes; influences the seed so different shreds
                produce different trees.

        Returns:
            A TurbineTree.
        """
        seed = hashlib.sha256(
            slot.to_bytes(8, 'big') +
            shred_index.to_bytes(4, 'big') +
            data
        ).digest()

        permutation = self.weighted_shuffle(seed)

        nodes = {}

        for position in range(self.n):
            validator_idx = permutation[position]
            nodes[position] = TreeNode(
                position=position,
                validator_idx=validator_idx,
                validator=self.validators[validator_idx],
                children=[],
                subtree_nodes=set()
            )

        for position in range(self.n):
            children = self.compute_children(position)
            nodes[position].children = children

        def compute_subtree(position: int) -> Set[int]:
            """Recursively populate subtree_nodes for this position."""
            node = nodes[position]

            if len(node.subtree_nodes) > 0:
                return node.subtree_nodes

            subtree = {node.validator_idx}

            for child_pos in node.children:
                if child_pos < self.n:
                    subtree |= compute_subtree(child_pos)

            node.subtree_nodes = subtree
            return subtree

        compute_subtree(0)

        root = nodes[0]
        layer1_positions = root.children
        layer1_children = [nodes[pos] for pos in layer1_positions if pos < self.n]

        return TurbineTree(
            shred_index=shred_index,
            slot=slot,
            seed=seed,
            permutation=permutation,
            nodes=nodes,
            root_node=root,
            layer1_children=layer1_children
        )

    def generate_block_trees(self, slot: int, num_shreds: int = 64) -> List[TurbineTree]:
        """
        Build Turbine trees for every shred in a block.

        Args:
            slot: slot number.
            num_shreds: number of shreds in the block (default 64).

        Returns:
            List of TurbineTree objects.
        """
        print(f"\nGenerating Turbine trees for slot {slot}...")

        trees = []
        for i in range(num_shreds):
            data = hashlib.sha256(f"shred_{i}".encode()).digest()
            tree = self.build_tree(i, slot, data)
            trees.append(tree)

            if (i + 1) % 10 == 0:
                print(f"  built {i + 1}/{num_shreds} trees", end='\r')

        print(f"  built {num_shreds}/{num_shreds} trees")
        return trees

    def print_tree_info(self, tree: TurbineTree, max_depth: int = 2):
        """
        Print structural summary of a Turbine tree.

        Args:
            tree: TurbineTree object.
            max_depth: maximum print depth (currently unused; kept for API).
        """
        print(f"\n{'='*70}")
        print(f"Shred {tree.shred_index} Turbine tree (slot {tree.slot})")
        print(f"{'='*70}")

        root = tree.root_node
        print(f"Root (position 0):")
        print(f"  validator:    {root.validator.pubkey[:8]}...")
        print(f"  stake:        {root.validator.stake / 1e9:.6f} SOL")
        print(f"  subtree size: {len(root.subtree_nodes)} validators")
        print(f"  children:     {len(root.children)}")

        print(f"\nLayer 1 ({len(tree.layer1_children)} children):")
        for i, child in enumerate(tree.layer1_children[:5]):
            print(f"  [{i}] pos {child.position}: "
                  f"{child.validator.pubkey[:8]}... "
                  f"(subtree {len(child.subtree_nodes)} nodes)")

        if len(tree.layer1_children) > 5:
            print(f"  ... and {len(tree.layer1_children) - 5} more")

        subtree_sizes = [len(c.subtree_nodes) for c in tree.layer1_children]
        if len(subtree_sizes) > 0:
            print(f"\nLayer 1 subtree sizes:")
            print(f"  min:  {min(subtree_sizes)}")
            print(f"  max:  {max(subtree_sizes)}")
            print(f"  mean: {sum(subtree_sizes) / len(subtree_sizes):.1f}")

        print(f"{'='*70}")


def main():
    """Example usage."""
    generator = TurbineTreeGenerator('solana_validators.json')

    slot = 100000
    trees = generator.generate_block_trees(slot, num_shreds=64)

    print("\n" + "="*70)
    print("Example: shred 0 tree structure")
    print("="*70)
    generator.print_tree_info(trees[0])

    print("\nExample: Layer 1 subtrees of shred 0")
    layer1_subtrees = trees[0].get_layer1_subtrees()
    for i, subtree in enumerate(layer1_subtrees[:3]):
        stake_sum = sum(generator.validators[v].stake for v in subtree)
        stake_pct = stake_sum / generator.total_stake * 100
        print(f"  subtree {i}: {len(subtree)} nodes, {stake_pct:.2f}% stake")

    print("\nExample: node at position 100")
    node = trees[0].get_node_at_position(100)
    if node:
        print(f"  validator:    {node.validator.pubkey[:16]}...")
        print(f"  subtree size: {len(node.subtree_nodes)}")
        print(f"  children:     {len(node.children)}")

    print("\nDone.")


if __name__ == '__main__':
    main()
