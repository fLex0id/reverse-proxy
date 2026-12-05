"""Verify duration, checkpoint recovery and the immutable-candidate gate."""

from concurrent.futures import Future
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('final_soak', ROOT / 'lab/final_soak.py')
soak = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(soak)


class InlineExecutor:
    def __init__(self, max_workers):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def submit(self, function, *args):
        future = Future()
        future.set_result(function(*args))
        return future


class StabilityJournal(unittest.TestCase):
    def run_sample(self, output, start='fresh', hours=6, evidence=None):
        elapsed = [0 if start == 'fresh' else 185]

        def wait(seconds):
            elapsed[0] += seconds

        clock = SimpleNamespace(monotonic=lambda: elapsed[0], time=lambda: 10000 + elapsed[0], sleep=wait)
        argv = ['soak', '--lab1', 'vps1', '--client', 'client', '--output', str(output),
                '--commit', 'fixed-commit', '--hours', str(hours)]
        if start != 'fresh':
            argv.append('--resume')
        if evidence:
            argv.extend(['--six-hour-evidence', str(evidence)])
        state = {'boot_id': 'fixed-boot', 'units': ['fixed-service']}
        response = {'transport': 'reality-xhttp2', 'tests': {'T1': 'PASS', 'T2': 'PASS', 'T3': 'PASS'}}
        with (
            patch.object(soak, 'time', clock),
            patch.object(soak, 'ThreadPoolExecutor', InlineExecutor),
            patch('sys.argv', argv),
            patch.object(soak.subprocess, 'check_output',
                         side_effect=lambda command, **_: 'fixed-commit' if 'rev-parse' in command else ''),
            patch.object(soak, 'source_identity', return_value='fixed-artifact'),
            patch.object(soak, 'resources', return_value=state),
            patch.object(soak, 'transcript', return_value=response),
            patch.object(soak, 'remote', return_value=(0, '')),
        ):
            return soak.main()

    def test_six_hours_requires_720_probes_and_seven_hourly_records(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / 'acceptance'
            self.assertFalse(self.run_sample(output))
            self.assertEqual(len(soak.journal(output / 'probes.jsonl', 'probe')), 720)
            self.assertEqual(len(soak.journal(output / 'hours.jsonl', 'hour')), 7)
            self.assertEqual(soak.receipt(output / 'finished.jsonl')['identity'], 'fixed-artifact')

    def test_resume_marks_missed_probes_and_samples_as_fail(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            soak.record(output / 'starting.jsonl', {'identity': 'fixed-artifact', 'commit': 'fixed-commit',
                                                   'started_unix': 10000, 'hours': 6})
            self.assertTrue(self.run_sample(output, start='resume'))
            first, *_ = soak.journal(output / 'hours.jsonl', 'hour')
            self.assertEqual(first['reason'], 'missed sample')
            self.assertIsNone(soak.journal(output / 'probes.jsonl', 'probe')[0]['rc'])

    def test_long_run_rejects_receipt_for_a_different_artifact(self):
        with tempfile.TemporaryDirectory() as work:
            evidence = Path(work)
            soak.record(evidence / 'finished.jsonl', {'hours': 6, 'result': 'PASS',
                                                     'identity': 'obsolete-artifact', 'commit': 'fixed-commit'})
            with self.assertRaisesRegex(SystemExit, 'does not establish a pass'):
                self.run_sample(evidence / 'long', hours=72, evidence=evidence)
