"""Extract verified APSIM and .NET application files from the official Linux image.
No Docker daemon, root privileges, source build, or system changes are required.
The image's distribution and usage terms still apply. Requires Linux x86_64.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import tarfile
import urllib.request

REPO = 'apsiminitiative/apsimng'

def install(destination):
    if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'AMD64'):
        raise RuntimeError('This lock is for Linux x86_64')
    root = Path(destination).resolve(); root.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(Path(__file__).with_name('apsim-image-lock.json').read_text())
    token = json.load(urllib.request.urlopen('https://auth.docker.io/token?service=registry.docker.io&scope=repository:'+REPO+':pull', timeout=60))['token']
    def extract(item):
        index, prefix = item
        layer = manifest['layers'][index]
        archive = root / (layer['digest'].split(':')[1]+'.tar.gz')
        if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != layer['digest'].split(':')[1]:
            request = urllib.request.Request('https://registry-1.docker.io/v2/'+REPO+'/blobs/'+layer['digest'], headers={'Authorization':'Bearer '+token})
            with urllib.request.urlopen(request, timeout=180) as response, archive.with_suffix('.part').open('wb') as output:
                shutil.copyfileobj(response, output)
            archive.with_suffix('.part').replace(archive)
        if archive.stat().st_size != layer['size'] or hashlib.sha256(archive.read_bytes()).hexdigest() != layer['digest'].split(':')[1]:
            raise RuntimeError('Layer checksum/size mismatch')
        count = 0
        with tarfile.open(archive) as tar:
            for member in tar:
                name = member.name.removeprefix('./')
                if not name.startswith(prefix+'/') or not member.isfile():
                    continue
                target = (root/name).resolve()
                if not target.is_relative_to(root):
                    raise ValueError('Unsafe archive path')
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, target.open('wb') as output:
                    shutil.copyfileobj(source, output)
                target.chmod(member.mode & 0o777)
                count += 1
        print(f'Verified and extracted {count} files from {layer["digest"]}', flush=True)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(extract, [(3, 'usr/share/dotnet'), (6, 'opt/apsim')]))
    command = [str(root/'usr/share/dotnet/dotnet'), str(root/'opt/apsim/Models.dll')]
    (root/'command.json').write_text(json.dumps(command, indent=2))
    (root/'provenance.json').write_text(json.dumps({'repository':REPO,'manifest':manifest,'command':command}, indent=2))
    print(json.dumps(command))
    return command

if __name__ == '__main__':
    parser=argparse.ArgumentParser();parser.add_argument('destination');args=parser.parse_args()
    install(args.destination)
