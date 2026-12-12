"""Isolated cold/warm builds, including replacement of a live executable."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ('runtime', 'dcc', 'tools'):
            (root / name).symlink_to(ROOT / name)
        shutil.copy(ROOT / 'dcc.py', root)
        scene = ROOT / 'examples/slat_gap.scene'
        assert 'slat/3' in scene.read_text()
        missing = root / 'missing.scene'
        missing.write_text(scene.read_text().replace('slat/3', 'slat/9'))

        def evaluate(src):
            result = subprocess.run([sys.executable, str(root / 'dcc.py'), 'run', str(src)],
                                    text=True, capture_output=True, timeout=90)
            if src == missing:
                assert 'assert FAIL "one board per path"' in result.stdout, result.stderr
                assert 'assert FAIL "clearance"' in result.stdout
            else:
                assert result.returncode == 0, result.stderr
                assert 'assert FAIL' not in result.stdout
                assert 'output f32 0.5' in result.stdout

        with ThreadPoolExecutor(4) as pool:
            # Both same-key and cross-key runtime bitcode races.
            list(pool.map(evaluate, [scene, scene, missing, scene]))
            exe = root / 'build/slat_gap'
            shutil.copy(shutil.which('sleep'), exe)
            with subprocess.Popen([str(exe), '60']) as live:
                try:
                    list(pool.map(evaluate, [scene] * 8))
                    assert live.poll() is None
                    assert b'output f32 0.5' in subprocess.check_output([str(exe)], timeout=5)
                finally:
                    live.terminate()
    print('parallel builds and numbered gap checks OK')


if __name__ == '__main__':
    main()
