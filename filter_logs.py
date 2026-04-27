#!/usr/bin/env python3
"""Filter out fork_stake log lines from a log file."""

import sys
from pathlib import Path

def filter_logs(input_file: str, output_file: str) -> tuple:
    """
    Filter out lines containing:
    - 'fork_stake slot:'
    - 'solana_core::repair::' (all logs from repair module)

    Returns tuple of (removed_count, kept_count).
    """
    removed_count = 0
    kept_count = 0

    with open(input_file, 'r') as f_in, open(output_file, 'w') as f_out:
        for line in f_in:
            # Check if line matches any filter criteria
            if ('fork_stake slot:' in line or
                'solana_core::repair::' in line):
                removed_count += 1
            else:
                f_out.write(line)
                kept_count += 1

    return removed_count, kept_count

if __name__ == '__main__':
    if len(sys.argv) < 2:
        input_file = 'test_data/phase3_after_drain_fix.log'
        output_file = 'test_data/phase3_after_drain_fix_filtered.log'
    else:
        input_file = sys.argv[1]
        output_file = sys.argv[2] if len(sys.argv) > 2 else input_file.replace('.log', '_filtered.log')

    input_path = Path(input_file)
    if not input_path.exists():
        print(f"Error: Input file '{input_file}' not found")
        sys.exit(1)

    print(f"Processing {input_file}...")
    removed, kept = filter_logs(input_file, output_file)

    print(f"✓ Done!")
    print(f"  - Lines removed: {removed:,}")
    print(f"  - Lines kept: {kept:,}")
    print(f"  - Output file: {output_file}")
