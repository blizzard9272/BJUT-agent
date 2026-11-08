"""Install a wheel into a fresh isolated environment using local dependency copies."""
import argparse,hashlib,importlib.metadata,json,shutil,subprocess,sys,zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]

def install(python,environment,wheel,seed):
    environment=environment.resolve();seed=seed.resolve();wheel=wheel.resolve()
    if not environment.is_relative_to(ROOT/'var') or environment.exists():raise ValueError('fresh_environment_under_var_required')
    if not seed.is_relative_to(ROOT) or not wheel.is_relative_to(ROOT/'var'):raise ValueError('local_project_inputs_required')
    site=seed/'Lib/site-packages'
    distributions=list(importlib.metadata.distributions(path=[str(site)]))
    business=next(d for d in distributions if d.metadata['Name']=='bjut-campus-backend')
    excluded={p.parts[0] for p in business.files if '..' not in p.parts}
    excluded|={'__pycache__','pip','setuptools','wheel','_distutils_hack','distutils-precedence.pth'}
    excluded|={p.name for p in site.glob('pip-*.dist-info')}|{p.name for p in site.glob('setuptools-*.dist-info')}|{p.name for p in site.glob('wheel-*.dist-info')}
    # Never bring editable project hooks into the new environment.
    if any('__editable__' in p.name or '.egg-link' in p.name for p in site.iterdir()):raise ValueError('editable_dependency_seed_refused')
    with zipfile.ZipFile(wheel) as z:
        metadata=next(n for n in z.namelist() if n.endswith('.dist-info/METADATA'))
        from email.parser import Parser
        info=Parser().parsestr(z.read(metadata).decode())
        if info['Name']!='bjut-campus-backend' or info['Version']!=(ROOT/'VERSION').read_text().strip():raise ValueError('wheel_product_mismatch')
    subprocess.run([str(python),'-m','venv',str(environment)],check=True)
    destination=environment/'Lib/site-packages'
    for item in site.iterdir():
        if item.name in excluded:continue
        if item.is_symlink():raise ValueError('linked_dependency_seed_refused')
        if item.is_dir():shutil.copytree(item,destination/item.name,dirs_exist_ok=True)
        else:shutil.copy2(item,destination/item.name)
    installed=environment/'Scripts/python.exe'
    subprocess.run([str(installed),'-m','pip','install','--no-index','--no-deps',str(wheel)],check=True)
    subprocess.run([str(installed),'-m','pip','check'],check=True)
    report={'environment':str(environment),'dependency_seed':str(seed),'dependency_mode':'local_copied_snapshot_no_download',
            'wheel':str(wheel),'wheel_sha256':hashlib.sha256(wheel.read_bytes()).hexdigest(),'editable':False}
    (environment/'installation.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--python',type=Path,required=True);p.add_argument('--environment',type=Path,required=True);p.add_argument('--wheel',type=Path,required=True);p.add_argument('--dependency-seed',type=Path,required=True);a=p.parse_args()
    print(json.dumps(install(a.python,a.environment,a.wheel,a.dependency_seed)))
