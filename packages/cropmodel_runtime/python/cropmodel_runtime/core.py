from __future__ import annotations

import dataclasses
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import tempfile
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

SCHEMA_VERSION = 1


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(path):
    path = Path(path)
    if path.is_file():
        return {path.name: digest(path)}
    if not path.is_dir():
        raise FileNotFoundError(path)
    files = {}
    for p in sorted(path.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'Symlinks are not accepted in input bundles: {p}')
        if p.is_file():
            files[p.relative_to(path).as_posix()] = digest(p)
    if not files:
        raise ValueError(f'Empty input bundle: {path}')
    return files


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)


def atomic_json(path, value):
    p = Path(path)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(canonical(value), encoding='utf-8')
    os.replace(tmp, p)


def inside(root, relative):
    root = Path(root).resolve()
    p = (root / relative).resolve()
    if not p.is_relative_to(root) or p == root:
        raise ValueError(f'Path escapes bundle: {relative}')
    return p


@dataclass
class RunSpec:
    model: str
    task_id: str
    template_dir: str
    entrypoint: str
    command: list[str]
    mappings: list[dict]
    parameters: list[dict] = field(default_factory=list)
    theta: dict[str, float] = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    runtime_files: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    timeout: float = 300

    def __post_init__(self):
        # Accept the same platform aliases as the native calibration API.
        from .platforms import model_platform
        platform = model_platform({'platform': self.model})
        self.model = 'apsim' if platform == 'apsim_ng' else platform

    def validate(self):
        if self.model not in ('dssat', 'apsim', 'daycent'):
            raise ValueError('model must be dssat, apsim (Next Generation), or daycent')
        if not self.task_id or not self.command or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError('task_id, command and positive timeout are required')
        if not Path(self.command[0]).is_absolute() or not Path(self.command[0]).is_file():
            raise ValueError('command[0] must be an absolute executable path')
        if not inside(self.template_dir, self.entrypoint).is_file():
            raise FileNotFoundError(self.entrypoint)
        specs = {p['name']: p for p in self.parameters}
        if len(specs) != len(self.parameters):
            raise ValueError('Duplicate parameter names')
        if set(self.theta) - set(specs):
            raise ValueError('Unknown parameters: ' + str(set(self.theta) - set(specs)))
        for key, value in self.theta.items():
            s = specs[key]
            if not math.isfinite(value) or not s['lower'] <= value <= s['upper']:
                raise ValueError(f'Parameter outside bounds: {key}')
        if not self.mappings:
            raise ValueError('At least one explicitly defined output mapping is required')
        identities = [(m['kind'], m['variable']) for m in self.mappings]
        if len(identities) != len(set(identities)):
            raise ValueError('Duplicate output mappings')
        for m in self.mappings:
            if m['kind'] not in ('daily', 'seasonal', 'event') or not m.get('unit'):
                raise ValueError('Output kind and unit are required')
        if self.options.get('continuous') and any(not m.get('cycle_column') for m in self.mappings):
            raise ValueError('Continuous runs require explicit cycle_column on every mapping')
        if self.model == 'daycent':
            from .daycent import validate_options
            validate_options(self)


@dataclass
class RunResult:
    task_id: str
    model: str
    status: str
    run_dir: str
    records: list[dict] = field(default_factory=list)
    message: str = ''
    fingerprint: str = ''


def _fingerprint(spec):
    content = dataclasses.asdict(spec)
    content['template_dir'] = tree_digest(spec.template_dir)
    content['runtime_hashes'] = {str(p): tree_digest(p) for p in spec.runtime_files}
    content['executable_hash'] = digest(spec.command[0])
    if spec.model == 'daycent' and spec.options.get('list_executable'):
        content['list_executable_hash'] = digest(spec.options['list_executable'])
    # Hash absolute command-file arguments (e.g. Models.dll and script launchers).
    content['command_file_hashes'] = {p: digest(p) for p in spec.command[1:] if Path(p).is_file()}
    if spec.model == 'dssat':
        # Variables that change results of the Rust version. Named here because cloud
        # workers have no cropmodel_data, whose dssat_settings() is the full helper.
        settings = {name: os.environ[name] for name in (
            'DSSAT_RELEASE', 'DSSAT_METHANE', 'DSSAT_FMOPT', 'DSSAT_ROOT', 'DSSAT_HOME') if os.environ.get(name)}
        if settings:
            content['dssat_settings'] = settings
    content['implementation'] = {
        p.name: digest(p) for p in Path(__file__).parent.glob('*.py')}
    import importlib.util
    for name in ('cropmodel_runtime', 'cropmodel_data'):
        package = importlib.util.find_spec(name)
        if package and package.submodule_search_locations:
            folder = Path(next(iter(package.submodule_search_locations)))
            content[name + '_implementation'] = {
                p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*.py')}
    import importlib.metadata
    content['parser_dependencies'] = {name: importlib.metadata.version(name) for name in ('numpy', 'pandas')}
    content['schema_version'] = SCHEMA_VERSION
    return hashlib.sha256(canonical(content).encode()).hexdigest(), content


from cropmodel_runtime.process import execute


@contextmanager
def _cache_lock(path, timeout):
    """OS-owned lock is released on crashes. Keep the lock inode after release."""
    with Path(path).open('a+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        start = time.monotonic()
        while True:
            try:
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if not isinstance(exc, (BlockingIOError, PermissionError)) and exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() - start > timeout:
                    raise TimeoutError('Cache lock timeout; another process owns this task') from exc
                time.sleep(0.05)
        try:
            # The POSIX launcher retains this descriptor until the model exits,
            # keeping the lock alive if the Python scheduler is killed.
            yield stream
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def run(spec: RunSpec, cache_dir, *, lock_timeout=60) -> RunResult:
    """Cache only validated successes; retry failures in fresh isolated workspaces."""
    from .adapters import DSSATAdapter, APSIMAdapter
    from .daycent import DayCentAdapter
    try:
        spec.validate()
        if Path(cache_dir).resolve().is_relative_to(Path(spec.template_dir).resolve()):
            raise ValueError('Cache directory must be outside the input template')
        key, provenance = _fingerprint(spec)
    except Exception as exc:
        return RunResult(spec.task_id, spec.model, 'error', '', message=str(exc))
    root = Path(cache_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target, lock = root / key, root / (key + '.lck')
    guard = _cache_lock(lock, lock_timeout)
    try:
        lock_stream = guard.__enter__()
    except TimeoutError as exc:
        return RunResult(spec.task_id, spec.model, 'error', str(target), message=str(exc), fingerprint=key)
    try:
        result_file = target / 'result.json'
        manifest_file = target / 'manifest.json'
        if result_file.exists() and manifest_file.exists():
            try:
                manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
                if manifest['result_sha256'] == digest(result_file) and manifest['fingerprint'] == key:
                    result = RunResult(**json.loads(result_file.read_text(encoding='utf-8')))
                    if result.status == 'success':
                        result.status = 'cached'
                        return result
            except (ValueError, KeyError, TypeError):
                pass
        if target.exists():
            # Keep prior failed/corrupted artifacts for diagnosis outside the active cache.
            archive = root / 'failed_attempts'
            archive.mkdir(exist_ok=True)
            destination = archive / f'{key}-{time.time_ns()}'
            if os.name == 'nt':
                # Job termination and lock release need not occur in a particular
                # order after scheduler death. Leave old native files in place;
                # the retry uses a different work folder even during OS cleanup.
                destination.mkdir()
                for name in ('result.json', 'manifest.json', 'failure.json'):
                    previous = target / name
                    if previous.exists():
                        os.replace(previous, destination / name)
            else:
                os.replace(target, destination)
        target.mkdir(exist_ok=(os.name == 'nt'))
        work = Path(tempfile.mkdtemp(prefix='work-', dir=target)) if os.name == 'nt' else target / 'work'
        shutil.copytree(spec.template_dir, work, dirs_exist_ok=(os.name == 'nt'))
        adapter = {'dssat': DSSATAdapter, 'apsim': APSIMAdapter,
                   'daycent': DayCentAdapter}[spec.model]()
        try:
            adapter.prepare(spec, work)
            if hasattr(adapter, 'execute'):
                adapter.execute(spec, work, lock_stream=lock_stream)
            else:
                command = adapter.command(spec, work)
                execute(command, work, spec.timeout, lock_stream=lock_stream)
            records = adapter.collect(spec, work)
            if not records:
                raise ValueError('Model produced no mapped output records')
            result = RunResult(spec.task_id, spec.model, 'success', str(work), records, fingerprint=key)
            atomic_json(result_file, dataclasses.asdict(result))
            atomic_json(manifest_file, {'fingerprint': key, 'provenance': provenance,
                                      'result_sha256': digest(result_file)})
            return result
        except Exception as exc:
            result = RunResult(spec.task_id, spec.model, 'error', str(work), message=str(exc), fingerprint=key)
            atomic_json(target / 'failure.json', dataclasses.asdict(result))
            return result
    finally:
        guard.__exit__(None, None, None)


def run_grid(specs, cache_dir, workers=1):
    if workers < 1:
        raise ValueError('workers must be positive')
    specs = list(specs)
    if len({s.task_id for s in specs}) != len(specs):
        raise ValueError('Duplicate task IDs in grid')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda s: run(s, cache_dir), specs))
