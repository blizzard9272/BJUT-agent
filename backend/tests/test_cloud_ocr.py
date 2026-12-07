"""Cloud OCR wiring, source provenance, cache and unknown-send protection."""
from contextlib import contextmanager
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import base64
import subprocess
import sys

import httpx
import pytest

from integrations import cloud_ocr
from documents.cloud_ocr import complete_manifest


@pytest.fixture
def ocr_env(tmp_path, monkeypatch):
    state = tmp_path / 'state';state.mkdir()
    env = tmp_path / '.env';env.write_text('DASHSCOPE_API_KEY=synthetic-ocr-key\n', encoding='utf-8')
    monkeypatch.setenv('BJUT_ENV_FILE', str(env));monkeypatch.setenv('BJUT_PROVIDER_CALLS_ALLOWED', 'true')
    from core import paths
    from security import data_domains
    monkeypatch.setattr(paths, 'runtime_root', lambda: state)
    @contextmanager
    def context(_):yield
    monkeypatch.setattr(data_domains, 'space_context', context)
    monkeypatch.setattr(data_domains, 'require_egress', lambda *args: None)
    cfg = {'batch_id': 'SYNTHETIC', 'ocr': {'provider': 'bailian', 'model': cloud_ocr.MODEL, 'enabled': True,
        'region': 'cn-beijing', 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}}
    monkeypatch.setattr(cloud_ocr, 'configuration', lambda _: cfg)
    image = tmp_path / 'synthetic.png'
    image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII='))
    return state, image, cfg


def test_cloud_request_and_exact_image_cache(ocr_env):
    state, image, cfg = ocr_env;calls = [];checks = []
    def handler(request):
        payload = json.loads(request.content);calls.append(payload)
        assert payload['model'] == cloud_ocr.MODEL and payload['stream'] is False
        assert payload['messages'][0]['content'][0]['image_url']['url'].startswith('data:image/png;base64,')
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': 'SYNTHETIC OCR'}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 3}})
    client = cloud_ocr.CloudOCR(image, transport=httpx.MockTransport(handler))
    first = client.recognize(image, source_check=lambda: checks.append(1))
    second = client.recognize(image, source_check=lambda: checks.append(1))
    assert first['text'] == second['text'] == 'SYNTHETIC OCR' and second['cached'] is True
    assert len(calls) == 1 and len(checks) == 3
    with sqlite3.connect(state / 'ocr/requests.sqlite3') as c:
        assert c.execute('SELECT status,input_tokens,output_tokens FROM requests').fetchall() == [('settled', 100, 3)]


def test_unknown_send_is_not_repeated_or_replaced_by_local(ocr_env):
    state, image, cfg = ocr_env;calls = []
    def fail(request):calls.append(1);return httpx.Response(500, text='private-provider-detail')
    client = cloud_ocr.CloudOCR(image, transport=httpx.MockTransport(fail))
    with pytest.raises(ValueError, match='asset_ocr_unavailable') as error:
        client.recognize(image, source_check=lambda: None)
    assert 'private-provider-detail' not in str(error.value)
    with pytest.raises(ValueError, match='asset_ocr_uncertain'):
        client.recognize(image, source_check=lambda: None)
    assert len(calls) == 1


def test_offline_worker_defers_images_without_importing_local_model(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    worker = root / 'services/document-parser/src/worker.py'
    interpreter = root / 'var/tools/document-parser/.venv/Scripts/python.exe'
    if not interpreter.is_file():pytest.skip('dedicated parser runtime unavailable')
    image = tmp_path / 'synthetic.png'
    output = tmp_path / 'parsed'
    code = "import importlib.util,sys,json;from PIL import Image;spec=importlib.util.spec_from_file_location('parser',sys.argv[1]);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);sys.modules['rapidocr_onnxruntime']=None;Image.new('RGB',(100,100),'white').save(sys.argv[2]);print(json.dumps(m.Parser(m.Path(sys.argv[3]),ocr_provider='bailian').parse(m.Path(sys.argv[2]),'synthetic.png')))"
    result = subprocess.run([str(interpreter), '-c', code, str(worker), str(image), str(output)], capture_output=True, check=True)
    parsed = json.loads(result.stdout)
    assert parsed['body'] == '' and len(parsed['blocks']) == 1
    assert parsed['blocks'][0]['ocr_pending'] is True
    class Client:
        def recognize(self, path, *, source_check):
            source_check()
            return {'text': 'Synthetic cloud text', 'model': cloud_ocr.MODEL, 'cache_key': 'synthetic', 'cached': False}
    done = complete_manifest(parsed, output, image, source_check=lambda: None, client=Client())
    assert 'Synthetic cloud text' in done['body'] and done['status'] == 'partial'
    block = done['blocks'][0]
    assert block['confidence'] is None and 'bbox' not in block and block['preview']
    assert done['ocr']['local_model_calls'] == 0
    artifact = output / block['preview'];artifact.write_bytes(b'changed')
    with pytest.raises(ValueError, match='asset_ocr_artifact_changed'):
        complete_manifest(parsed, output, image, source_check=lambda: None, client=Client())


def test_ocr_endpoint_and_model_are_pinned():
    value = {'provider': 'bailian', 'enabled': True, 'model': cloud_ocr.MODEL, 'region': 'cn-beijing',
             'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}
    cloud_ocr.validate_ocr_policy(value)
    for change in ({'model': 'other'}, {'base_url': 'https://example.com'}, {'region': 'other'}, {'enabled': False}):
        with pytest.raises(ValueError, match='asset_ocr_config_invalid'):
            cloud_ocr.validate_ocr_policy(dict(value, **change))
