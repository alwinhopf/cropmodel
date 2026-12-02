"""One read-only physical input policy for every cloud payload path."""
from pathlib import Path
try:
    from cropmodel_data.input_quality import audit_input_quality
except ImportError as exc:
    raise RuntimeError('Cloud input acceptance requires the coordinated cropmodel-data build with input_quality; install the reviewed local wheels or matching immutable release') from exc
try:
    from .cloud_io import sha256_file
except ImportError:
    from cloud_io import sha256_file


_ACCEPT_CACHE = {}


def accept_inputs(paths):
    reports = []
    for path in sorted(set(map(Path, paths))):
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        report = _ACCEPT_CACHE.get(key)
        if report is None:
            report = audit_input_quality(path, 'weather' if path.suffix.upper() == '.WTH' else 'soil')
            if not report['valid']:
                raise ValueError(f'Local input QA rejected {path}: {report["issues"][:3]}')
            if sha256_file(path) != report['sha256']:
                raise ValueError('Input changed during quality acceptance')
            _ACCEPT_CACHE[key] = report
        reports.append(report)
    if not reports:
        raise ValueError('No physical inputs accepted')
    return {'policy': reports[0]['policy'], 'files': [{k: r[k] for k in ('path', 'sha256')} for r in reports]}
