"""Build the pinned APSIM command-line source on Apple Silicon, without Rosetta.

Downloads the verified .NET SDK and upstream source into an ignored local cache.
No model source is edited; AnyCPU is a compiler target. GUI support is outside
this installer. See the upstream source license before distributing build output.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import urllib.request


def file_hash(path, algorithm='sha512'):
    value = hashlib.new(algorithm)
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def download(url, target, expected):
    target = Path(target)
    if target.exists() and file_hash(target) == expected:
        return
    partial = target.with_suffix(target.suffix + '.part')
    # Preserve partial files so a retry can resume large archives when supported.
    offset = partial.stat().st_size if partial.exists() else 0
    request = urllib.request.Request(url, headers={'Range': f'bytes={offset}-'} if offset else {})
    with urllib.request.urlopen(request, timeout=180) as response:
        with partial.open('ab' if offset and response.status == 206 else 'wb') as output:
            shutil.copyfileobj(response, output, 1024 * 1024)
    if file_hash(partial) != expected:
        partial.unlink()
        raise RuntimeError(f'Checksum mismatch: {target.name}; no archive extracted.')
    partial.replace(target)


def extract_files(archive, destination):
    """Extract regular files only; refuse traversal and never follow archive links."""
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as source:
        for member in source:
            if not member.isfile():
                continue
            target = (root / member.name).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f'Unsafe archive path: {member.name}')
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as input_file, target.open('wb') as output:
                shutil.copyfileobj(input_file, output)
            target.chmod(member.mode & 0o777)


def install(destination, no_restore=False):
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise RuntimeError('This source-build lock targets Apple Silicon macOS.')
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = json.loads(Path(__file__).with_name('apsim-macos-arm64-lock.json').read_text())
    sdk_archive, source_archive = root / 'sdk.tar.gz', root / 'source.tar.gz'
    download(lock['sdk']['url'], sdk_archive, lock['sdk']['sha512'])
    download(lock['source']['url'], source_archive, lock['source']['sha512'])
    dotnet = root / 'sdk/dotnet'
    source = root / 'source' / ('ApsimX-' + lock['source']['commit'])
    if not dotnet.exists():
        extract_files(sdk_archive, root / 'sdk')
    if not (source / 'Models/Models.csproj').exists():
        extract_files(source_archive, root / 'source')
    env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1',
               DOTNET_GENERATE_ASPNET_CERTIFICATE='false', DOTNET_CLI_HOME=str(root / 'cli-home'),
               NUGET_PACKAGES=str(root / 'nuget'))
    build = [str(dotnet), 'build', str(source / 'Models/Models.csproj'), '--configuration', 'Release',
             '--runtime', 'osx-arm64', '--no-self-contained', '-p:PlatformTarget=AnyCPU']
    if no_restore:
        build.append('--no-restore')
    print('Building the native ARM command-line engine; log: ' + str(root / 'build.log'), flush=True)
    with (root / 'build.log').open('w') as log:
        subprocess.run(build, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    application = source / 'bin/Release/net8.0/osx-arm64'
    if not (application / 'Models.dll').exists():
        raise RuntimeError('Build completed without the expected Models.dll.')
    # Existing operational validators consume this descriptor layout on any OS.
    (root / 'opt').mkdir(exist_ok=True)
    (root / 'usr/share').mkdir(parents=True, exist_ok=True)
    for link, target in [(root / 'opt/apsim', application), (root / 'usr/share/dotnet', root / 'sdk')]:
        if not link.exists():
            link.symlink_to(target, target_is_directory=True)
        elif link.resolve() != target.resolve():
            raise RuntimeError(f'Refusing an incompatible engine layout: {link}')
    command = [str(dotnet), str(application / 'Models.dll')]
    version = subprocess.check_output(command + ['--version'], env=env, text=True).strip()
    provenance = {'kind': 'native macOS ARM64 source build', 'lock': lock, 'build_command': build,
                  'command': command, 'reported_version': version,
                  'models_sha256': file_hash(application / 'Models.dll', 'sha256'),
                  'runtime_architecture': platform.machine(),
                  'note': 'Unmodified upstream source; not the installed official Intel binary or a GUI build.'}
    (root / 'provenance.json').write_text(json.dumps(provenance, indent=2))
    (root / 'command.json').write_text(json.dumps(command, indent=2))
    print(json.dumps(provenance, indent=2), flush=True)
    return command


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--no-restore', action='store_true', help='Use an already restored NuGet cache.')
    args = parser.parse_args()
    install(args.destination, args.no_restore)
