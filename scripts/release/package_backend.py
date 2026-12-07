"""Validate the explicit product/package version relation and build an offline wheel."""
import argparse,re,subprocess,sys,tomllib,zipfile,shutil
from email.parser import Parser
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]

def check():
    value=(ROOT/'VERSION').read_text('utf-8').strip()
    configured=tomllib.loads((ROOT/'backend/pyproject.toml').read_text('utf-8'))['project']['version']
    if not re.fullmatch(r'\d+\.\d+\.\d+',value) or configured!=value:
        raise RuntimeError('product_package_version_mismatch')
    return value

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path);a=p.parse_args();version=check()
    if a.output:
        output=a.output.resolve();output.mkdir(parents=True,exist_ok=False)
        source=output/'_build-source';source.mkdir()
        shutil.copytree(ROOT/'backend/src',source/'src',ignore=shutil.ignore_patterns('__pycache__','*.egg-info','*.cache','*.pyc'))
        for name in ['pyproject.toml','requirements.txt']:shutil.copyfile(ROOT/'backend'/name,source/name)
        subprocess.run([sys.executable,'-m','pip','wheel','--no-cache-dir','--no-deps','--no-build-isolation','--no-index',str(source),'-w',str(output)],check=True)
        wheels=list(output.glob('*.whl'));assert len(wheels)==1
        with zipfile.ZipFile(wheels[0]) as archive:
            assert not any(n.endswith(('/faqs.py','/faq_management.py','/faq_evidence.py')) for n in archive.namelist())
            name=next(n for n in archive.namelist() if n.endswith('.dist-info/METADATA'))
            assert Parser().parsestr(archive.read(name).decode())['Version']==version
    print('Product and package version verified: '+version)
if __name__=='__main__':main()
