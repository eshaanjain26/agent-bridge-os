import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = """
import assert from 'node:assert/strict';
const { mergeEvents, newest } = await import(process.argv[1]);
const e = (seq, type = 'step', extra = {}) => ({ seq, event_id: 'e' + seq, type, ...extra });
let shown = mergeEvents([], [e(2), e(1)]);
assert.deepEqual(shown.map((x) => x.seq), [1, 2]);
shown = mergeEvents(shown, [e(3)]);
assert.deepEqual(mergeEvents(shown, [e(1)]).map((x) => x.seq), [1, 2, 3]);   // stale: nothing lost
assert.equal(mergeEvents(shown, []).length, 3);
shown = mergeEvents(shown, [e(4, 'tombstone', { supersedes: 'e2' })]);
assert.equal(shown.length, 4);
assert.equal(shown[1].removed_by, 'tombstone');
assert.equal(mergeEvents(shown, [e(2)])[1].removed_by, 'tombstone');        // stale: stays removed
assert.equal(newest({ head: 5 }, { head: 4 }).head, 5);
assert.equal(newest({ head: 5 }, { head: 6 }).head, 6);
assert.equal(newest(null, { head: 1 }).head, 1);
"""


class MergeTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_late_and_partial_replies_remove_nothing(self):
        module = "file://" + os.path.join(ROOT, "static", "js", "merge.js")
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, module],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
