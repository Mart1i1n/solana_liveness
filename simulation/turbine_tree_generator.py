"""
Solana Turbine Tree Generator

独立的Turbine树生成工具，从真实的验证者数据生成Turbine广播树。

使用方法:
    generator = TurbineTreeGenerator('solana_validators.json')
    trees = generator.generate_block_trees(slot=100000, num_shreds=64)
    
    # 访问单个树
    tree = trees[0]
    print(f"Shred 0 的树结构:")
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
    """验证者"""
    pubkey: str
    stake: int
    
    def __hash__(self):
        return hash(self.pubkey)
    
    def __eq__(self, other):
        return self.pubkey == other.pubkey


@dataclass
class TreeNode:
    """Turbine树中的节点"""
    position: int  # 在排列中的位置 (0-799)
    validator_idx: int  # 验证者索引
    validator: Validator  # 验证者对象
    children: List[int]  # 子节点的位置列表
    subtree_nodes: Set[int]  # 子树包含的所有验证者索引


@dataclass
class TurbineTree:
    """一个shred的完整Turbine树"""
    shred_index: int  # shred索引 (0-63)
    slot: int  # slot编号
    seed: bytes  # 用于weighted shuffle的seed
    
    # 树结构
    permutation: List[int]  # weighted shuffle后的验证者排列
    nodes: Dict[int, TreeNode]  # position -> TreeNode的映射
    
    # 快速访问
    root_node: TreeNode  # 根节点 (position=0)
    layer1_children: List[TreeNode]  # Layer 1的所有children
    
    def get_node_at_position(self, position: int) -> TreeNode:
        """获取指定位置的节点"""
        return self.nodes.get(position)
    
    def get_subtree(self, position: int) -> Set[int]:
        """获取从指定位置开始的子树（所有后代节点）"""
        node = self.nodes.get(position)
        if node:
            return node.subtree_nodes
        return set()
    
    def get_layer1_subtrees(self) -> List[Set[int]]:
        """获取所有Layer 1 children的子树"""
        return [child.subtree_nodes for child in self.layer1_children]


class TurbineTreeGenerator:
    """Solana Turbine树生成器"""
    
    def __init__(self, validator_file: str, fanout: int = 200):
        """
        初始化生成器
        
        Args:
            validator_file: 验证者JSON文件路径
            fanout: Turbine fanout参数（默认200）
        """
        self.FANOUT = fanout
        self.validators = self._load_validators(validator_file)
        self.n = len(self.validators)
        self.total_stake = sum(v.stake for v in self.validators)
        
        print(f"Turbine树生成器初始化完成:")
        print(f"  验证者数量: {self.n}")
        print(f"  总stake: {self.total_stake / 1e9:.2f} SOL")
        print(f"  FANOUT: {self.FANOUT}")
        print(f"  Layer 1大小: {min(self.FANOUT, self.n)}")
    
    def _load_validators(self, filename: str) -> List[Validator]:
        """从JSON文件加载验证者数据"""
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
        Solana的weighted shuffle算法
        
        使用ChaCha20 PRNG根据stake权重对验证者进行随机排列。
        Stake越高的验证者越可能排在前面。
        
        Args:
            seed: 32字节的seed
        
        Returns:
            验证者索引的排列 (0到n-1)
        """
        indices = list(range(self.n))
        weights = [v.stake for v in self.validators]
        
        # 使用ChaCha20作为PRNG
        cipher = ChaCha20.new(key=seed[:32], nonce=b'\x00'*8)
        
        def next_u64():
            return int.from_bytes(cipher.encrypt(b'\x00'*8), 'little')
        
        # Weighted shuffle
        for i in range(self.n):
            # 计算剩余验证者的总权重
            total = sum(weights[indices[j]] for j in range(i, self.n))
            
            if total == 0:
                # 如果剩余权重为0，随机打乱剩余部分
                remaining = indices[i:]
                import random
                random.shuffle(remaining)
                indices[i:] = remaining
                break
            
            # 根据权重随机选择
            r = next_u64() % total
            cumsum = 0
            for j in range(i, self.n):
                cumsum += weights[indices[j]]
                if r < cumsum:
                    pos = j - i
                    break
            
            # 交换到位置i
            indices[i], indices[i + pos] = indices[i + pos], indices[i]
        
        return indices
    
    def compute_children(self, position: int) -> List[int]:
        """
        计算节点的children位置
        
        Solana的Turbine算法中，每个节点有FANOUT个children，
        children的位置按照特定的跳跃模式排列。
        
        Args:
            position: 节点在排列中的位置
        
        Returns:
            children的位置列表
        """
        if position == 0:
            # Root的children是位置1到FANOUT
            offset = 0
        else:
            # 非root节点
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
        为单个shred构建Turbine树
        
        Args:
            shred_index: shred索引 (0-63)
            slot: slot编号
            data: shred数据（可选，用于生成不同的seed）
        
        Returns:
            TurbineTree对象
        """
        # 生成seed
        seed = hashlib.sha256(
            slot.to_bytes(8, 'big') + 
            shred_index.to_bytes(4, 'big') +
            data
        ).digest()
        
        # Weighted shuffle
        permutation = self.weighted_shuffle(seed)
        
        # 构建树节点
        nodes = {}
        
        # 先创建所有节点
        for position in range(self.n):
            validator_idx = permutation[position]
            nodes[position] = TreeNode(
                position=position,
                validator_idx=validator_idx,
                validator=self.validators[validator_idx],
                children=[],
                subtree_nodes=set()
            )
        
        # 计算每个节点的children
        for position in range(self.n):
            children = self.compute_children(position)
            nodes[position].children = children
        
        # 计算每个节点的子树（递归）
        def compute_subtree(position: int) -> Set[int]:
            """递归计算子树"""
            node = nodes[position]
            
            if len(node.subtree_nodes) > 0:
                # 已经计算过了
                return node.subtree_nodes
            
            # 子树包含自己
            subtree = {node.validator_idx}
            
            # 递归添加所有children的子树
            for child_pos in node.children:
                if child_pos < self.n:
                    subtree |= compute_subtree(child_pos)
            
            node.subtree_nodes = subtree
            return subtree
        
        # 计算所有节点的子树
        compute_subtree(0)
        
        # 提取Layer 1 children
        root = nodes[0]
        layer1_positions = root.children  # Root的children就是Layer 1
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
        为一个区块的所有shreds生成Turbine树
        
        Args:
            slot: slot编号
            num_shreds: shred数量（默认64）
        
        Returns:
            TurbineTree对象列表
        """
        print(f"\n生成slot {slot}的Turbine树...")
        
        trees = []
        for i in range(num_shreds):
            # 为每个shred生成不同的数据，确保不同的seed
            data = hashlib.sha256(f"shred_{i}".encode()).digest()
            tree = self.build_tree(i, slot, data)
            trees.append(tree)
            
            if (i + 1) % 10 == 0:
                print(f"  已生成 {i + 1}/{num_shreds} 棵树", end='\r')
        
        print(f"  已生成 {num_shreds}/{num_shreds} 棵树 ✓")
        return trees
    
    def print_tree_info(self, tree: TurbineTree, max_depth: int = 2):
        """
        打印树的结构信息
        
        Args:
            tree: TurbineTree对象
            max_depth: 打印的最大深度
        """
        print(f"\n{'='*70}")
        print(f"Shred {tree.shred_index} 的Turbine树 (Slot {tree.slot})")
        print(f"{'='*70}")
        
        # Root信息
        root = tree.root_node
        print(f"Root (位置0):")
        print(f"  验证者: {root.validator.pubkey[:8]}...")
        print(f"  Stake: {root.validator.stake / 1e9:.6f} SOL")
        print(f"  子树大小: {len(root.subtree_nodes)} 个验证者")
        print(f"  直接children: {len(root.children)} 个")
        
        # Layer 1信息
        print(f"\nLayer 1 ({len(tree.layer1_children)} 个children):")
        for i, child in enumerate(tree.layer1_children[:5]):  # 只显示前5个
            print(f"  [{i}] 位置{child.position}: "
                  f"{child.validator.pubkey[:8]}... "
                  f"(子树{len(child.subtree_nodes)}个节点)")
        
        if len(tree.layer1_children) > 5:
            print(f"  ... 还有 {len(tree.layer1_children) - 5} 个children")
        
        # 统计信息
        subtree_sizes = [len(c.subtree_nodes) for c in tree.layer1_children]
        if len(subtree_sizes) > 0:
            print(f"\nLayer 1子树大小统计:")
            print(f"  最小: {min(subtree_sizes)}")
            print(f"  最大: {max(subtree_sizes)}")
            print(f"  平均: {sum(subtree_sizes) / len(subtree_sizes):.1f}")
        
        print(f"{'='*70}")


def main():
    """示例用法"""
    # 1. 初始化生成器
    generator = TurbineTreeGenerator('solana_validators.json')
    
    # 2. 生成单个slot的所有树
    slot = 100000
    trees = generator.generate_block_trees(slot, num_shreds=64)
    
    # 3. 查看第一个shred的树
    print("\n" + "="*70)
    print("示例：查看shred 0的树结构")
    print("="*70)
    generator.print_tree_info(trees[0])
    
    # 4. 获取Layer 1子树
    print("\n示例：获取shred 0的Layer 1子树")
    layer1_subtrees = trees[0].get_layer1_subtrees()
    for i, subtree in enumerate(layer1_subtrees[:3]):  # 只显示前3个
        stake_sum = sum(generator.validators[v].stake for v in subtree)
        stake_pct = stake_sum / generator.total_stake * 100
        print(f"  子树{i}: {len(subtree)}个节点, {stake_pct:.2f}% stake")
    
    # 5. 访问特定位置的节点
    print("\n示例：访问位置100的节点")
    node = trees[0].get_node_at_position(100)
    if node:
        print(f"  验证者: {node.validator.pubkey[:16]}...")
        print(f"  子树大小: {len(node.subtree_nodes)}")
        print(f"  Children数量: {len(node.children)}")
    
    print("\n完成！")


if __name__ == '__main__':
    main()