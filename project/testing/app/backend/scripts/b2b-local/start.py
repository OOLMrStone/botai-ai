#!/usr/bin/env python3
"""Compatibility entry point for the single saved-file cabinet builder."""
import argparse
import subprocess
import sys
from common import SOURCE, INSTANCE

parser = argparse.ArgumentParser(description=__doc__)
parser.parse_args()
subprocess.run([sys.executable, str(SOURCE / 'run_testing.py'), '--instance', INSTANCE], check=True)
