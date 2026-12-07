"""Finish image/PDF OCR in the backend; the file parser remains network-free."""
from hashlib import sha256
from pathlib import Path
from time import monotonic

from integrations.cloud_ocr import CloudOCR


def complete_manifest(parsed, output, target, *, source_check, client=None):
    client = client or CloudOCR(target)
    output = Path(output).resolve()
    blocks = [];requests = 0;started = monotonic()
    for block in parsed['blocks']:
        if not block.get('ocr_pending'):
            blocks.append(block);continue
        if monotonic() - started > 600:
            raise ValueError('asset_ocr_time_limit')
        name = block['preview']
        path = (output / name).resolve()
        if not path.is_relative_to(output) or name not in parsed['artifacts']:
            raise ValueError('asset_ocr_artifact_invalid')
        expected = parsed['artifact_sha256'][name]
        def verify():
            source_check()
            if sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError('asset_ocr_artifact_changed')
        result = client.recognize(path, source_check=verify)
        requests += not result.get('cached', False)
        value = {k: v for k, v in block.items() if k != 'ocr_pending'}
        value.update(kind='ocr', text=result['text'] or '未识别到文字；请核对原图。', trusted=bool(result['text']),
                     ocr_provider='bailian', ocr_model=result['model'], confidence=None,
                     ocr_cache_key=result['cache_key'])
        # No invented line boxes or confidence. Physical page and original image
        # remain the citation locator for a cloud-recognized image block.
        value.pop('bbox', None)
        blocks.append(value)
    if sum(len(b['text']) for b in blocks) > 100000:
        raise ValueError('asset_text_limit')
    parsed = dict(parsed, blocks=blocks)
    parsed['body'] = '\n\n'.join('## ' + b['id'] + ' · ' + b['locator'] + '\n' + b['text'] for b in blocks if b.get('trusted'))
    parsed['warnings'] = list(dict.fromkeys([*parsed['warnings'], '云端OCR未提供逐字置信度或坐标，请核对原图；页码和原图定位保留。']))
    parsed['status'] = 'partial' if parsed['body'] else 'needs_review'
    parsed['ocr'] = {'provider': 'bailian', 'model': client.MODEL if hasattr(client, 'MODEL') else 'qwen-vl-ocr-2025-11-20',
                     'new_requests': requests, 'local_model_calls': 0}
    return parsed
