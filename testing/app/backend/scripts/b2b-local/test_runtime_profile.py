"""Offline checks for isolated profiles, cold startup and source provenance."""
import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import common
import provenance


class RuntimeProfileTests(unittest.TestCase):
    def profile(self, name):
        return subprocess.run([sys.executable, str(Path(__file__).with_name('common.py')), '--shell-profile'],
                              env={**os.environ, 'B2B_LOCAL_INSTANCE': name}, capture_output=True, text=True)

    def test_profiles_have_separate_project_storage_and_ports(self):
        default = self.profile('default')
        partner = self.profile('partner-check')
        self.assertEqual(default.returncode, 0)
        self.assertEqual(partner.returncode, 0)
        for value in ('botai-b2b-local-partner-check', 'runtime/b2b-local-partner-check', '13014', '18096', '18037'):
            self.assertIn(value, partner.stdout)
            self.assertNotIn(value, default.stdout)
        for value in ('13004', '18086', '18027'):
            self.assertIn(value, default.stdout)

    def test_unknown_profile_rejected_before_any_output(self):
        result = self.profile('../production')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')

    def test_legacy_start_delegates_to_current_saved_file_builder(self):
        with (patch.object(sys, 'argv', ['start.py']), patch('subprocess.run') as run):
            runpy.run_path(str(Path(__file__).with_name('start.py')), run_name='__main__')
        run.assert_called_once_with(
            [sys.executable, str(common.SOURCE / 'run_testing.py'), '--instance', common.INSTANCE], check=True)

    def test_legacy_export_cannot_restore_a_head_based_build(self):
        with patch('subprocess.run') as run, patch('subprocess.check_output') as output:
            with self.assertRaisesRegex(SystemExit, 'run_testing.py'):
                runpy.run_path(str(Path(__file__).with_name('prepare-ai.py')), run_name='__main__')
        run.assert_not_called()
        output.assert_not_called()


if __name__ == '__main__':
    unittest.main()
