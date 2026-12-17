#!/usr/bin/env python3
"""Validate returned site-expert workbook; preview by default, explicit apply only."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hydraulics.site_review_exchange import import_workbook

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('workbook', type=Path)
parser.add_argument('--apply', action='store_true')
parser.add_argument('--expected-revision', type=int)
args = parser.parse_args()
try:
    print(json.dumps(import_workbook(args.workbook, args.apply, args.expected_revision), indent=2, allow_nan=False))
except (ValueError, KeyError, OSError) as exc:
    parser.exit(2, str(exc) + '\n')
