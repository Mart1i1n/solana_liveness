#!/usr/bin/env python3
"""
Fetch real validator data from Solana mainnet.
Usage: python fetch_solana_validators.py
"""

import json
import requests
from datetime import datetime


def fetch_validators_from_rpc():
    """Fetch validator data from a Solana RPC endpoint."""
    print("=" * 70)
    print("Fetching validator data from Solana mainnet RPC...")
    print("=" * 70)

    rpc_endpoints = [
        "https://api.mainnet-beta.solana.com",
        "https://solana-api.projectserum.com",
        "https://rpc.ankr.com/solana",
    ]

    for rpc_url in rpc_endpoints:
        print(f"\nTrying: {rpc_url}")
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
                print(f"  HTTP error: {response.status_code}")
                continue

            data = response.json()

            if 'error' in data:
                print(f"  RPC error: {data['error']}")
                continue

            validators = []
            for va in data['result']['current']:
                validators.append({
                    'pubkey': va['nodePubkey'],
                    'stake': int(va['activatedStake']),
                    'commission': va.get('commission', 0),
                    'vote_pubkey': va.get('votePubkey', ''),
                })

            for va in data['result'].get('delinquent', []):
                validators.append({
                    'pubkey': va['nodePubkey'],
                    'stake': int(va['activatedStake']),
                    'commission': va.get('commission', 0),
                    'vote_pubkey': va.get('votePubkey', ''),
                    'delinquent': True
                })

            print(f"  fetched {len(validators)} validators")
            return validators, rpc_url

        except requests.exceptions.Timeout:
            print(f"  timeout")
        except requests.exceptions.RequestException as e:
            print(f"  request failed: {e}")
        except Exception as e:
            print(f"  unknown error: {e}")

    print("\nAll RPC endpoints failed")
    return None, None


def save_validators_data(validators, rpc_url):
    """Save validator data to a JSON file."""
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

    print(f"\nData written to: {filename}")
    return filename


def print_statistics(validators):
    """Print summary statistics for the fetched validator set."""
    print("\n" + "=" * 70)
    print("Validator statistics")
    print("=" * 70)

    total_stake = sum(v['stake'] for v in validators)
    stakes = sorted([v['stake'] for v in validators], reverse=True)

    print(f"\nTotal validators: {len(validators)}")
    print(f"Total stake:      {total_stake / 1e9:,.2f} SOL")
    print(f"Mean stake:       {total_stake / len(validators) / 1e9:,.2f} SOL")
    print(f"Median stake:     {stakes[len(stakes)//2] / 1e9:,.2f} SOL")

    print(f"\nTop 10 validators:")
    top10_validators = sorted(validators, key=lambda x: x['stake'], reverse=True)[:10]
    top10_stake = sum(v['stake'] for v in top10_validators)

    for i, v in enumerate(top10_validators, 1):
        stake_pct = v['stake'] / total_stake * 100
        print(f"  {i:2d}. {v['pubkey'][:16]}... "
              f"{v['stake']/1e9:>10,.2f} SOL ({stake_pct:5.2f}%)")

    print(f"\nTop-10 share:     {top10_stake / total_stake * 100:.2f}%")

    top20_stake = sum(stakes[:20]) / total_stake * 100
    top50_stake = sum(stakes[:50]) / total_stake * 100
    top100_stake = sum(stakes[:100]) / total_stake * 100

    print(f"\nStake distribution:")
    print(f"  top 20:  {top20_stake:.2f}%")
    print(f"  top 50:  {top50_stake:.2f}%")
    print(f"  top 100: {top100_stake:.2f}%")

    small_validators = [v for v in validators if v['stake'] < 100_000 * 1e9]
    print(f"\nValidators with < 100k SOL: {len(small_validators)} "
          f"({len(small_validators)/len(validators)*100:.1f}%)")


def create_simplified_format(filename):
    """Emit a simplified JSON containing only pubkey and stake fields."""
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

    print(f"Simplified data written to: {simple_filename}")
    return simple_filename


def main():
    print("\n" + "=" * 70)
    print("Solana mainnet validator data fetcher")
    print("=" * 70)

    validators, rpc_url = fetch_validators_from_rpc()

    if validators is None:
        print("\nUnable to fetch validator data. Check network connectivity.")
        print("\nFallback options:")
        print("  1. Use Solana CLI: solana validators --output json > validators.json")
        print("  2. Manual download from:")
        print("     - https://solanabeach.io/validators")
        print("     - https://www.validators.app/")
        return

    print_statistics(validators)

    full_filename = save_validators_data(validators, rpc_url)
    simple_filename = create_simplified_format(full_filename)

    print("\n" + "=" * 70)
    print("Done.")
    print("=" * 70)
    print(f"\nOutputs:")
    print(f"  full:       {full_filename}")
    print(f"  simplified: {simple_filename}")
    print(f"  size:       {len(validators) * 100 / 1024:.1f} KB")


if __name__ == '__main__':
    main()
