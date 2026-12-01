"""Browser-queue regressions requiring Node, with no browser launches."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'Node is needed for the isolated browser-queue fixture')
class LaneRunnerQueueTest(unittest.TestCase):
    def test_cached_saved_and_pending_jobs_are_never_claimed_again(self):
        here = Path(__file__).resolve().parent
        proc = subprocess.run(['node', str(here / 'lane_runner_queue_fixture.js'),
                               str(here.parent / 'claimreg/notebooklm/lane-runner.js')],
                              capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
