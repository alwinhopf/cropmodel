from setuptools import setup
from setuptools.command.build_py import build_py

CORE = {'__init__','cloud_runner','job_controller','cloud_io','dssat_worker','oci_provider',
        'payload_builder','orchestrator','dns_bootstrap','native_ssh','colab_runner',
        'artifact_contract','resource_admission','input_acceptance','study_workflow','analysis_worker','acceptance_cases'}
class CloudBuild(build_py):
    def run(self):
        super().run()
        from pathlib import Path
        root=Path(self.build_lib).resolve()
        package=root/'cropmodel_cloud'
        for path in package.rglob('*'):
            if not path.resolve().is_relative_to(root): raise RuntimeError('Unexpected build path')
            if path.is_file() and (path.suffix=='.pyc' or (path.suffix=='.sh' and path.name not in {'build_rust.sh','worker_startup.sh','worker_shutdown.sh','orchestrator_startup.sh','orchestrator_shutdown.sh','oci_worker_startup.sh','oci_worker_shutdown.sh','oci_orchestrator_startup.sh','oci_orchestrator_shutdown.sh'}) or (path.suffix=='.py' and path.stem not in CORE)):
                path.unlink()
    def find_package_modules(self, package, package_dir):
        return [m for m in super().find_package_modules(package, package_dir) if m[1] in CORE]
setup(cmdclass={'build_py':CloudBuild})
