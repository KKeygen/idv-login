import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'src'))
from update_version import is_newer_release


class UpdateVersionTests(unittest.TestCase):
    def test_only_newer_releases_prompt(self):
        cases = [
            ('6.3', 'v6.3.0-stable', False),
            ('v6.3-beta', '6.3.0-stable', True),
            ('v6.3.0-stable', '6.3-beta', False),
            ('v6.3.4-stable', 'v6.3.5-beta', True),
            ('v6.3.4-beta', 'v6.3.3-stable', False),
            ('v6.9-stable', 'v6.10-beta', True),
            (' V6.3.0-BETA ', 'v6.3-beta', False),
            ('v6.3.4-stable', 'v6.3.4', False),
        ]
        for current, candidate, expected in cases:
            with self.subTest(current=current, candidate=candidate):
                self.assertIs(is_newer_release(current, candidate), expected)

    def test_invalid_versions_are_not_ordered(self):
        for version in ('', 'main', 'v6.3.4-rc', 'v6.3.4.1-stable', '6', None):
            with self.subTest(version=version):
                self.assertIsNone(is_newer_release('6.3-stable', version))
                self.assertIsNone(is_newer_release(version, '6.3-stable'))


if __name__ == '__main__':
    unittest.main()
