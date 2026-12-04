"""Empty SSH arguments are an ordinary outage, not an array error."""

from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class MissingManagementChannel(unittest.TestCase):
    def test_commands_fail_once_when_no_authenticated_path_is_available(self):
        body = r'''
set -uo pipefail
source "$1"
need_vps1() { :; }
ssh_args() { return 1; }
ssh() { echo 'unexpected ssh invocation' >&2; return 2; }
die() { printf '%s\n' "$*" >&2; exit 1; }
"$2" true
'''
        for command in ('cmd_ssh', 'vps2_run'):
            with self.subTest(command=command):
                result = subprocess.run(['bash', '-c', body, 'test', str(ROOT / 'src/mod/control.sh'), command],
                                        check=False, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn('bad array subscript', result.stderr)
                self.assertNotIn('unexpected ssh invocation', result.stderr)
                if command == 'cmd_ssh':
                    self.assertIn('сейчас недоступен', result.stderr)
