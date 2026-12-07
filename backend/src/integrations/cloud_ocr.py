"""Bailian OCR for verified local image artifacts; no local inference fallback."""
import base64
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
from uuid import uuid4

import httpx
from dotenv import dotenv_values

capability = ContextVar('approved_cloud_ocr_send', default=None)
MODEL = 'qwen-vl-ocr-2025-11-20'


def validate_ocr_policy(value):
    if (not isinstance(value, dict) or value.get('provider') != 'bailian' or value.get('model') != MODEL
            or value.get('enabled') is not True or value.get('region') != 'cn-beijing'
            or not re.fullmatch(r'https://(?:dashscope\.aliyuncs\.com|[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)/compatible-mode/v1', value.get('base_url', ''))):
        raise ValueError('asset_ocr_config_invalid')


def configuration(target):
    from security.cloud_embedding import require_authorization
    cfg = require_authorization(target)
    validate_ocr_policy(cfg.get('ocr'))
    return cfg


def permits(target):
    grant = capability.get()
    if not grant or grant['target'] != str(Path(target).resolve()):
        return False
    from security.cloud_embedding import authorization_hash
    return grant['policy_hash'] == authorization_hash(configuration(target))


class CloudOCR:
    def __init__(self, target, *, transport=None):
        self.target = Path(target)
        self.transport = transport

    def recognize(self, path, *, source_check):
        # The caller verifies the current source/parent version and artifact root
        # both before cache lookup and immediately before any paid transmission.
        if os.environ.get('BJUT_PROVIDER_CALLS_ALLOWED', 'true').lower() != 'true':
            raise ValueError('asset_ocr_calls_disabled')
        source_check()
        cfg = configuration(self.target)
        from security.cloud_embedding import authorization_hash
        from core.paths import runtime_root
        path = Path(path)
        raw = path.read_bytes()
        if not 24 <= len(raw) <= 10 * 1024 * 1024:
            raise ValueError('asset_ocr_image_limit')
        if raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[12:16] != b'IHDR':
            raise ValueError('asset_ocr_image_limit')
        width, height = struct.unpack('>II', raw[16:24])
        if not width or not height or width * height > 24_000_000:
            raise ValueError('asset_ocr_image_limit')
        local = dotenv_values(os.environ['BJUT_ENV_FILE'], encoding='utf-8-sig', interpolate=False)
        expected = {'BJUT_OCR_PROVIDER': cfg['ocr']['provider'], 'BJUT_OCR_MODEL': MODEL,
                    'BJUT_OCR_BASE_URL': cfg['ocr']['base_url'], 'BJUT_OCR_REGION': cfg['ocr']['region']}
        if any(local.get(k) and local[k].strip() != v for k, v in expected.items()):
            raise ValueError('asset_ocr_config_invalid')
        key = (local.get('BJUT_OCR_API_KEY') or local.get('DASHSCOPE_API_KEY') or '').strip()
        if not key:
            raise ValueError('asset_ocr_not_configured')
        ocr = cfg['ocr'];endpoint = ocr['base_url'] + '/chat/completions'
        image_hash = sha256(raw).hexdigest()
        cache_key = sha256(json.dumps([ocr, image_hash, 'plain-text-preserve-order-v1'], sort_keys=True).encode()).hexdigest()
        directory = runtime_root() / 'ocr'
        directory.mkdir(exist_ok=True)
        output = directory / (cache_key + '.private.json')
        ledger = sqlite3.connect(directory / 'requests.sqlite3', timeout=30)
        ledger.execute('''CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,cache_key TEXT,model TEXT,
            batch_id TEXT,policy_hash TEXT,image_sha256 TEXT,status TEXT,started_at TEXT,ended_at TEXT,
            input_tokens INTEGER,output_tokens INTEGER,error_code TEXT)''')
        ledger.commit()
        if output.exists():
            cached = json.loads(output.read_text('utf-8'))
            if (cached.get('cache_key') != cache_key or cached.get('text_sha256') != sha256(cached['text'].encode()).hexdigest()):
                ledger.close();raise ValueError('asset_ocr_cache_invalid')
            ledger.close()
            return dict(cached, cached=True)
        ledger.execute('BEGIN IMMEDIATE')
        if ledger.execute("SELECT 1 FROM requests WHERE cache_key=? AND status IN ('started','uncertain')", (cache_key,)).fetchone():
            ledger.close();raise ValueError('asset_ocr_uncertain')
        request_id = uuid4().hex
        ledger.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?, ?,NULL,NULL,NULL,NULL)',
            (request_id, cache_key, MODEL, cfg['batch_id'], authorization_hash(cfg), image_hash, 'started', datetime.now(timezone.utc).isoformat()))
        ledger.commit()
        token = None
        try:
            source_check()
            latest = configuration(self.target)
            if authorization_hash(latest) != authorization_hash(cfg):
                raise ValueError('asset_ocr_authorization_changed')
            token = capability.set({'target': str(self.target.resolve()), 'policy_hash': authorization_hash(cfg), 'endpoint': endpoint,
                                    'image_sha256': image_hash})
            from security.data_domains import space_context, require_egress
            with space_context(self.target):
                require_egress('ocr', self.target)
                with httpx.Client(transport=self.transport, timeout=httpx.Timeout(120, connect=5),
                                  trust_env=False, follow_redirects=False) as client:
                    payload = {'model': MODEL, 'messages': [{'role': 'user', 'content': [
                        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(raw).decode()}, 'max_pixels': 8388608},
                        {'type': 'text', 'text': '只提取图片中可见文字，按阅读顺序保留换行。不要解释、补充或猜测，无法辨认的字用?表示。'}]}],
                        'stream': False, 'max_tokens': 8192, 'temperature': 0}
                    with client.stream('POST', endpoint, headers={'Authorization': 'Bearer ' + key}, json=payload) as response:
                        if response.status_code != 200:
                            raise ValueError('asset_ocr_unavailable')
                        data = bytearray()
                        for part in response.iter_bytes():
                            data.extend(part)
                            if len(data) > 1024 * 1024:
                                raise ValueError('asset_ocr_response_invalid')
            value = json.loads(data)
            choice = value['choices'][0];text = choice['message']['content']
            if choice['finish_reason'] != 'stop' or not isinstance(text, str) or len(text) > 100000:
                raise ValueError('asset_ocr_response_invalid')
            usage = value.get('usage') or {}
            used = {k: usage.get(k, 0) for k in ('prompt_tokens', 'completion_tokens')}
            if any(type(v) is not int or v < 0 for v in used.values()):
                raise ValueError('asset_ocr_response_invalid')
            result = {'model': MODEL, 'text': text.strip(), 'cache_key': cache_key, 'cached': False,
                      'usage': used, 'image_sha256': image_hash, 'text_sha256': sha256(text.strip().encode()).hexdigest(),
                      'confidence': None, 'bounding_boxes': None,
                      'estimated_cost_yuan_reference_only': (used['prompt_tokens'] * .3 + used['completion_tokens'] * .5) / 1_000_000}
            temporary = output.with_suffix('.tmp')
            temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            temporary.replace(output)
            with ledger:
                ledger.execute("UPDATE requests SET status='settled',ended_at=?,input_tokens=?,output_tokens=? WHERE id=?",
                    (datetime.now(timezone.utc).isoformat(), used['prompt_tokens'], used['completion_tokens'], request_id))
            return result
        except Exception as error:
            with ledger:
                ledger.execute("UPDATE requests SET status='uncertain',ended_at=?,error_code=? WHERE id=?",
                    (datetime.now(timezone.utc).isoformat(), 'asset_ocr_unavailable', request_id))
            code = str(error) if isinstance(error, ValueError) and re.fullmatch(r'asset_ocr_[a-z_]+', str(error)) else 'asset_ocr_unavailable'
            raise ValueError(code) from None
        finally:
            if token is not None:
                capability.reset(token)
            ledger.close()
