"""Run an explicitly supplied cropmodel payload in an interactive Colab runtime.

Results are ephemeral unless an output directory on persistent storage is selected.
Periodic checkpoint archives are exported during execution and upon completion.
"""
import argparse
import hashlib
import inspect
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def ensure_build_tools(install_deps=False):
    missing = [tool for tool in ('cmake', 'gfortran') if not shutil.which(tool)]
    if not missing:
        return
    if install_deps:
        apt_get = shutil.which('apt-get')
        if not apt_get:
            raise RuntimeError('apt-get is required when --install-build-deps is passed')
        subprocess.run([apt_get, 'update', '-qq'], check=True)
        subprocess.run([apt_get, 'install', '-y', '-qq', 'build-essential', 'gfortran', 'cmake'], check=True)
        missing = [tool for tool in ('cmake', 'gfortran') if not shutil.which(tool)]
    if missing:
        raise RuntimeError(
            f"Missing required build tools ({', '.join(missing)}); "
            "pass --install-build-deps or install build-essential, gfortran, and cmake"
        )


def extract_payload(payload, work):
    with tarfile.open(payload, 'r:gz') as archive:
        for member in archive.getmembers():
            p = PurePosixPath(member.name)
            if p.is_absolute() or '..' in p.parts or '\\' in member.name or not (member.isfile() or member.isdir()):
                raise ValueError(f'Unsafe payload member: {member.name}')
        extract_kwargs = {'filter': 'data'} if 'filter' in inspect.signature(archive.extractall).parameters else {}
        archive.extractall(work, **extract_kwargs)
    manifest = json.loads((work / 'payload_manifest.json').read_text(encoding='utf-8'))
    for name, digest in manifest['files'].items():
        p = PurePosixPath(name)
        if p.is_absolute() or '..' in p.parts or '\\' in name or sha256(work.joinpath(*p.parts)) != digest:
            raise ValueError(f'Payload checksum mismatch: {name}')


def run(payload, expected_sha256, work, workers, output, resume=None,
        checkpoint_interval=300, overwrite_work=False, install_build_deps=False):
    payload, work, output = Path(payload).resolve(strict=True), Path(work), Path(output)
    if sha256(payload) != expected_sha256.lower():
        raise ValueError('Payload SHA-256 mismatch')
    if checkpoint_interval < 0:
        raise ValueError('checkpoint_interval must be non-negative')
    if work.exists():
        if resume is not None or overwrite_work:
            shutil.rmtree(work)
        else:
            raise ValueError('Work directory already exists; choose a new empty path')
    if workers < 1 or workers > (len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)):
        raise ValueError('Workers must be within the available CPU allocation')
    ensure_build_tools(install_deps=install_build_deps)
    work.mkdir(parents=True)
    started = time.time()
    extract_payload(payload, work)
    meta_path = work / 'scenario_meta.json'
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    meta['workers'] = workers
    meta_path.write_text(json.dumps(meta, indent=2), encoding='utf-8')
    results = work / 'results'
    results.mkdir(exist_ok=True)
    if str(work) not in sys.path:
        sys.path.insert(0, str(work))
    try:
        from .cloud_io import import_results, export_results
    except ImportError:
        from cloud_io import import_results, export_results
    if resume:
        import_results(resume, results)
    cmake_bin = shutil.which('cmake')
    if not cmake_bin:
        raise RuntimeError('Missing required cmake executable')
    with tempfile.TemporaryDirectory(prefix='cropmodel-build-') as tmp:
        build, install = Path(tmp) / 'build', Path(tmp) / 'install'
        subprocess.run([cmake_bin, '-S', str(work / 'dssat_source'), '-B', str(build), '-DCMAKE_INSTALL_PREFIX=' + str(install), '-DCMAKE_BUILD_TYPE=Release'], check=True)
        subprocess.run([cmake_bin, '--build', str(build), '--parallel', str(workers), '--target', 'install'], check=True)
        binaries = sorted(p for p in install.rglob('dscsm*') if p.is_file() and os.access(p, os.X_OK))
        if len(binaries) != 1:
            raise RuntimeError(f'Expected one DSSAT executable, found {len(binaries)}')
        for profile in install.glob('DSSATPRO.*48'):
            shutil.copy2(profile, work / profile.name)
        env = os.environ.copy()
        binary = binaries[0]
        if (work / 'rust_source' / 'Cargo.toml').is_file():
            # Run the Rust version instead, with the data files of the DSSAT source built above.
            bash = shutil.which('bash')
            if not bash:
                raise RuntimeError('Missing required bash executable')
            built = subprocess.run([bash, str(work / 'build_rust.sh'), str(work / 'rust_source'), str(Path(tmp) / 'rust')],
                                   check=True, stdout=subprocess.PIPE, text=True)
            binary = Path(built.stdout.strip())
            env['DSSAT_ROOT'] = str(install)
        env.update(DSSAT_WORK_DIR=str(work), DSSAT_CSM=str(binary))
        (results / 'colab_run.json').write_text(json.dumps({
            'payload_sha256': expected_sha256.lower(),
            'workers': workers,
            'started_unix': started,
            'binary_sha256': sha256(binary),
            'checkpoint_interval_seconds': checkpoint_interval,
        }, indent=2), encoding='utf-8')
        output.parent.mkdir(parents=True, exist_ok=True)
        export_lock = threading.Lock()
        stop_event = threading.Event()

        def _periodic_export():
            while not stop_event.wait(checkpoint_interval):
                with export_lock:
                    try:
                        export_results(results, output)
                    except OSError:
                        pass

        exporter = None
        if checkpoint_interval > 0:
            exporter = threading.Thread(target=_periodic_export, daemon=True)
            exporter.start()
        try:
            code = subprocess.run([sys.executable, str(work / 'dssat_worker.py')], cwd=work, env=env).returncode
        finally:
            stop_event.set()
            if exporter is not None:
                exporter.join(timeout=30)
            with export_lock:
                export_results(results, output)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--payload', required=True)
    parser.add_argument('--sha256', required=True, help='Expected full payload SHA-256')
    parser.add_argument('--work-dir', default='/content/cropmodel-work')
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--output', default='/content/cropmodel-results.tar.gz')
    parser.add_argument('--resume', help='Previously exported checksummed results archive')
    parser.add_argument('--checkpoint-interval', type=float, default=300, help='Seconds between periodic result exports (0 to disable)')
    parser.add_argument('--overwrite-work', action='store_true', help='Remove existing work directory before extracting')
    parser.add_argument('--install-build-deps', action='store_true', help='Install gfortran/cmake via apt-get if missing')
    args = parser.parse_args()
    return run(
        args.payload,
        args.sha256,
        args.work_dir,
        args.workers,
        args.output,
        resume=args.resume,
        checkpoint_interval=args.checkpoint_interval,
        overwrite_work=args.overwrite_work,
        install_build_deps=args.install_build_deps,
    )


if __name__ == '__main__':
    raise SystemExit(main())
