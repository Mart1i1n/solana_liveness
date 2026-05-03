#!/usr/bin/env python3
"""
获取Solana Mainnet真实验证者数据
使用方法：python fetch_solana_validators.py
"""

import json
import requests
from datetime import datetime


def fetch_validators_from_rpc():
    """从Solana RPC获取验证者数据"""
    print("=" * 70)
    print("从Solana Mainnet RPC获取验证者数据...")
    print("=" * 70)
    
    # Solana mainnet RPC endpoints
    rpc_endpoints = [
        "https://api.mainnet-beta.solana.com",
        "https://solana-api.projectserum.com",
        "https://rpc.ankr.com/solana",
    ]
    
    for rpc_url in rpc_endpoints:
        print(f"\n尝试连接: {rpc_url}")
        try:
            response = requests.post(
                rpc_url,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "getVoteAccounts"
                },
                timeout=30
            )
            
            if response.status_code != 200:
                print(f"  ✗ HTTP错误: {response.status_code}")
                continue
            
            data = response.json()
            
            if 'error' in data:
                print(f"  ✗ RPC错误: {data['error']}")
                continue
            
            # 成功获取数据
            validators = []
            for va in data['result']['current']:
                validators.append({
                    'pubkey': va['nodePubkey'],
                    'stake': int(va['activatedStake']),
                    'commission': va.get('commission', 0),
                    'vote_pubkey': va.get('votePubkey', ''),
                })
            
            # 也获取delinquent validators（可选）
            for va in data['result'].get('delinquent', []):
                validators.append({
                    'pubkey': va['nodePubkey'],
                    'stake': int(va['activatedStake']),
                    'commission': va.get('commission', 0),
                    'vote_pubkey': va.get('votePubkey', ''),
                    'delinquent': True
                })
            
            print(f"  ✓ 成功获取 {len(validators)} 个验证者")
            return validators, rpc_url
            
        except requests.exceptions.Timeout:
            print(f"  ✗ 连接超时")
        except requests.exceptions.RequestException as e:
            print(f"  ✗ 请求失败: {e}")
        except Exception as e:
            print(f"  ✗ 未知错误: {e}")
    
    print("\n所有RPC endpoints都失败了")
    return None, None


def save_validators_data(validators, rpc_url):
    """保存验证者数据到JSON文件"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"solana_validators_{timestamp}.json"
    
    data = {
        'timestamp': datetime.now().isoformat(),
        'rpc_endpoint': rpc_url,
        'validator_count': len(validators),
        'total_stake': sum(v['stake'] for v in validators),
        'validators': validators
    }
    
    with open(filename, 'w') as f:
        json.dump(data, f, indent=2)
    
    print(f"\n数据已保存到: {filename}")
    return filename


def print_statistics(validators):
    """打印统计信息"""
    print("\n" + "=" * 70)
    print("验证者统计信息")
    print("=" * 70)
    
    total_stake = sum(v['stake'] for v in validators)
    stakes = sorted([v['stake'] for v in validators], reverse=True)
    
    print(f"\n总验证者数: {len(validators)}")
    print(f"总质押量: {total_stake / 1e9:,.2f} SOL")
    print(f"平均质押: {total_stake / len(validators) / 1e9:,.2f} SOL")
    print(f"中位数质押: {stakes[len(stakes)//2] / 1e9:,.2f} SOL")
    
    # Top 10 validators
    print(f"\n前10个验证者:")
    top10_validators = sorted(validators, key=lambda x: x['stake'], reverse=True)[:10]
    top10_stake = sum(v['stake'] for v in top10_validators)
    
    for i, v in enumerate(top10_validators, 1):
        stake_pct = v['stake'] / total_stake * 100
        print(f"  {i:2d}. {v['pubkey'][:16]}... "
              f"{v['stake']/1e9:>10,.2f} SOL ({stake_pct:5.2f}%)")
    
    print(f"\n前10名控制的总质押: {top10_stake / total_stake * 100:.2f}%")
    
    # Stake distribution
    top20_stake = sum(stakes[:20]) / total_stake * 100
    top50_stake = sum(stakes[:50]) / total_stake * 100
    top100_stake = sum(stakes[:100]) / total_stake * 100
    
    print(f"\n质押分布:")
    print(f"  前20名: {top20_stake:.2f}%")
    print(f"  前50名: {top50_stake:.2f}%")
    print(f"  前100名: {top100_stake:.2f}%")
    
    # Small validators
    small_validators = [v for v in validators if v['stake'] < 100_000 * 1e9]  # < 100k SOL
    print(f"\n质押<100k SOL的验证者: {len(small_validators)} ({len(small_validators)/len(validators)*100:.1f}%)")


def create_simplified_format(filename):
    """创建简化格式的数据文件（只包含必要字段）"""
    with open(filename, 'r') as f:
        data = json.load(f)
    
    simplified = {
        'timestamp': data['timestamp'],
        'validator_count': data['validator_count'],
        'total_stake': data['total_stake'],
        'validators': [
            {
                'pubkey': v['pubkey'],
                'stake': v['stake']
            }
            for v in data['validators']
        ]
    }
    
    simple_filename = filename.replace('.json', '_simple.json')
    with open(simple_filename, 'w') as f:
        json.dump(simplified, f, indent=2)
    
    print(f"简化格式数据已保存到: {simple_filename}")
    return simple_filename


def main():
    print("\n" + "=" * 70)
    print("Solana Mainnet 验证者数据获取工具")
    print("=" * 70)
    
    # 获取数据
    validators, rpc_url = fetch_validators_from_rpc()
    
    if validators is None:
        print("\n无法获取验证者数据。请检查网络连接。")
        print("\n备选方案:")
        print("1. 使用VPN")
        print("2. 使用Solana CLI: solana validators --output json > validators.json")
        print("3. 从这些网站手动下载:")
        print("   - https://solanabeach.io/validators")
        print("   - https://www.validators.app/")
        return
    
    # 打印统计信息
    print_statistics(validators)
    
    # 保存数据
    full_filename = save_validators_data(validators, rpc_url)
    simple_filename = create_simplified_format(full_filename)
    
    print("\n" + "=" * 70)
    print("完成！")
    print("=" * 70)
    print(f"\n你现在可以使用这些文件:")
    print(f"1. 完整数据: {full_filename}")
    print(f"2. 简化数据: {simple_filename}")
    print(f"\n将简化数据文件发送给我，我会用它运行模拟器。")
    print(f"文件大小约: {len(validators) * 100 / 1024:.1f} KB")


if __name__ == '__main__':
    main()