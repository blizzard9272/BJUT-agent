"""Explicit deployment paths. Importing source never discovers a private target."""
from dataclasses import dataclass
import json
import os
from pathlib import Path


def required_path(name: str, *, file=False) -> Path:
    raw=os.environ.get(name)
    if not raw or not Path(raw).is_absolute():
        raise RuntimeError('missing_absolute_path:' + name)
    value=Path(raw).resolve()
    if not (value.is_file() if file else value.is_dir()):
        raise RuntimeError('configured_path_unavailable:' + name)
    return value


def runtime_root() -> Path:
    return required_path('BJUT_RUNTIME_ROOT')


def parser_root() -> Path:
    return required_path('BJUT_PARSER_ROOT')


def parser_source_root() -> Path:
    return required_path('BJUT_PARSER_SOURCE_ROOT')


def collector_ports() -> tuple[int, int]:
    try:
        api=int(os.environ.get('BJUT_COLLECTOR_PORT',18106))
        proxy=int(os.environ.get('BJUT_PROXY_PORT',18105))
        if api==proxy or not all(1024<=p<=65535 for p in (api,proxy)):
            raise ValueError()
        return api,proxy
    except (TypeError,ValueError):
        raise RuntimeError('collector_ports_invalid') from None


@dataclass(frozen=True)
class Paths:
    source: Path
    state: Path
    frontend: Path
    collector: Path
    parser: Path
    parser_source: Path
    version_file: Path
    runtime_file: Path
    target: Path
    runtime: dict

    @classmethod
    def load(cls):
        source=required_path('BJUT_SOURCE_ROOT')
        if source / 'core' / 'paths.py' != Path(__file__).resolve():
            raise RuntimeError('source_root_mismatch')
        state=runtime_root()
        frontend=required_path('BJUT_FRONTEND_DIST')
        collector=required_path('BJUT_COLLECTOR_ROOT')
        parser=parser_root()
        parser_source=parser_source_root()
        version_file=required_path('BJUT_VERSION_FILE',file=True)
        if not (collector/'src/collector.mjs').is_file() or not (parser_source/'src/worker.py').is_file():
            raise RuntimeError('service_source_missing')
        collector_ports()
        runtime_file=required_path('BJUT_RUNTIME_FILE',file=True)
        runtime=json.loads(runtime_file.read_text('utf-8'))
        if (runtime.get('data_domain')!='internal_personal' or runtime.get('external_allowed') is not False
                or Path(runtime.get('home','')).resolve()!=state
                or not str(runtime.get('rag_budget_run_id','')).startswith('P33-')):
            raise RuntimeError('personal_runtime_mismatch')
        raw=runtime.get('target','')
        target=Path(raw)
        if not target.is_absolute() or not target.is_file() or not target.name.endswith('.pg.json'):
            raise RuntimeError('personal_target_not_initialized')
        descriptor=json.loads(target.read_text('utf-8'))
        if descriptor.get('data_domain')!='internal_personal' or not descriptor.get('space_id'):
            raise RuntimeError('personal_target_identity_missing')
        if not (source/'main.py').is_file() or not (frontend/'index.html').is_file():
            raise RuntimeError('source_or_frontend_missing')
        return cls(source,state,frontend,collector,parser,parser_source,version_file,runtime_file,target.resolve(),runtime)
