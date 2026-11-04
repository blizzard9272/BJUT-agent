from pathlib import Path
import os
ROOT=Path(__file__).resolve().parents[3]
state=ROOT/'backend/tests/_output/source-migration/test-state'
state.mkdir(parents=True,exist_ok=True)
os.environ.setdefault('BJUT_RUNTIME_ROOT',str(state))
os.environ.setdefault('BJUT_COLLECTOR_ROOT',str(ROOT/'services/portal-collector'))
os.environ.setdefault('BJUT_PARSER_ROOT',str(ROOT/'work/P3_Intranet/Personal/AssetRuntime'))

os.environ.setdefault('BJUT_PARSER_SOURCE_ROOT',str(ROOT/'services/document-parser'))
os.environ.setdefault('BJUT_VERSION_FILE',str(ROOT/'VERSION'))


import pytest

@pytest.fixture(scope='package', autouse=True)
def isolate_personal_graph_installation():
    """The personal installer mutates shared adapters; undo at package boundary."""
    from agent import rag_agent, rag_graph, personal_graph
    from security import data_domains
    modules = (rag_agent, rag_graph, personal_graph, data_domains)
    saved = [(module, dict(vars(module))) for module in modules]
    workflow = dict(vars(rag_graph.Workflow))
    originals = dict(personal_graph._originals)
    yield
    for module, values in saved:
        for key, value in values.items():
            setattr(module, key, value)
    for key, value in workflow.items():
        if key not in {'__dict__', '__weakref__'}:
            setattr(rag_graph.Workflow, key, value)
    personal_graph._originals.clear()
    personal_graph._originals.update(originals)
