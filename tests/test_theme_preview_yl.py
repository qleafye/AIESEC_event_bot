import shutil
import subprocess

from tests._paths import REPO_ROOT


def test_preview_request_ignores_stale_results_and_reports_failure():
    node = shutil.which("node")
    assert node, "Node is required for the preview behavior test"
    module = (REPO_ROOT / "miniapp/static/js/screens/settings.js").as_uri()
    script = r"""
import assert from 'node:assert/strict';
const { createThemePreviewRequest } = await import(process.argv[1]);
const jobs = [], painted = [], errors = [];
const request = createThemePreviewRequest(
  changes => new Promise((resolve, reject) => jobs.push({ changes, resolve, reject })),
  value => painted.push(value), error => errors.push(error.message));
const old = request.invalidate();
const first = request.run(old, [{key: 'preset', value: 'realtalk'}]);
const current = request.invalidate();
const second = request.run(current, []);
jobs[1].resolve('saved'); await second;
jobs[0].resolve('stale'); await first;
assert.deepEqual(painted, ['saved']);
const fail = request.invalidate();
const third = request.run(fail, []);
jobs[2].reject(new Error('offline')); await third;
assert.deepEqual(errors, ['offline']);
const last = request.invalidate();
const fourth = request.run(last, []);
request.dispose(); jobs[3].resolve('after unmount'); await fourth;
assert.deepEqual(painted, ['saved']);
"""
    result = subprocess.run([node, "--input-type=module", "-e", script, module],
                            capture_output=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
