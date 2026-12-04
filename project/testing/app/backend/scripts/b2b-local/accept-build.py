#!/usr/bin/env python3
"""Record acceptance of the current verified saved-file build; never start services."""
import argparse
from common import RUNTIME, assert_isolated, assert_local_docker, assert_project_owner, runtime_lock
from provenance import current_build, running_ids, write_state, read_state

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--accepted-build', required=True)
parser.add_argument('--security-reviewed', action='store_true', required=True,
                    help='Use only after root/security acceptance and mock HTTP checks')
args = parser.parse_args()
assert_isolated()
assert_local_docker()
assert_project_owner()
with runtime_lock():
    proof = current_build()
    receipt = read_state(RUNTIME / 'partner-mock-verification.json')
    if (proof['buildId'] != args.accepted_build or running_ids() != proof['images']
            or receipt.get('buildId') != proof['buildId'] or receipt.get('images') != proof['images']
            or receipt.get('passed') is not True):
        raise SystemExit('Current saved sources/images/mock verification differ; build not accepted')
    write_state(RUNTIME / 'accepted-build.json', {
        'schemaVersion': 2, 'buildId': proof['buildId'], 'securityReviewed': True})
print('Current saved-file build accepted; no runtime/model action.')
