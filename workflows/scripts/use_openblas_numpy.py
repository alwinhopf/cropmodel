"""Replace only NumPy's wheel on Apple Silicon, retaining its installed version.

Some Accelerate builds emit false matmul floating-point warnings (NumPy #28687).
The macosx_11_0_arm64 wheel uses OpenBLAS. No warning filters are installed.
Run with the intended environment's Python; other operating systems are rejected.
"""
import importlib.metadata
from pathlib import Path
import platform
import subprocess
import sys
import tempfile


def main():
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        raise SystemExit('This wheel workaround is only for native Apple Silicon Python.')
    version = importlib.metadata.version('numpy')
    with tempfile.TemporaryDirectory(prefix='numpy-openblas-') as folder:
        subprocess.run([sys.executable, '-m', 'pip', 'download', '--no-deps',
                        '--only-binary=:all:', '--platform', 'macosx_11_0_arm64',
                        '--dest', folder, f'numpy=={version}'], check=True)
        wheels = list(Path(folder).glob('numpy-*.whl'))
        if len(wheels) != 1:
            raise RuntimeError('Expected exactly one NumPy wheel')
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--force-reinstall',
                        '--no-deps', str(wheels[0])], check=True)
    subprocess.run([sys.executable, '-m', 'pip', 'check'], check=True)


if __name__ == '__main__':
    main()
