"""Run with python3 tests/test_wasm_direct.py (requires Node and LLVM)."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/wasm'))
from build_wasm import build_wasm


def main():
    with tempfile.TemporaryDirectory() as work:
        files = []
        for src in ('examples/hello.scene', 'examples/slat_gap.scene',
                    'tests/direct_fixture.scene'):
            wasm = Path(work) / (Path(src).stem + '.wasm')
            build_wasm(str(ROOT / src), str(wasm), work, direct=True)
            files.append(wasm)
        subprocess.run(['node', ROOT / 'tests/direct.cjs', *files], check=True)


if __name__ == '__main__':
    main()
