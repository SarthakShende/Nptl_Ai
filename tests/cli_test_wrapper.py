#!/usr/bin/env python3
"""Test wrapper that enables permissive safety policy before running main."""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from engine import safety
safety.set_policy(safety.permissive_test_policy(base_dir=PROJECT_ROOT))

from main import main
raise SystemExit(main(sys.argv[1:]))
