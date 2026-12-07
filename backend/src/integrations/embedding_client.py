"""Bounded Beijing Bailian embeddings; disabled until explicitly configured locally."""
from dataclasses import dataclass, field
import json
import os
import re

import httpx
import numpy as np
from dotenv import dotenv_values

from integrations.llm_client import ENV_FILE
from persistence.m62_budget import M62BudgetError, mark_uncertain, reserve_embedding, settle_request

def _rag_budget(target=None):
    if target is not None:
        from persistence.rag_budget import RagBudget
        return RagBudget(target)
    if not os.environ.get('BJUT_RAG_BUDGET_DB'):
        return None
    from persistence.rag_budget import RagBudget
    return RagBudget()

MODEL = 'text-embedding-v4'
BASE_URL = 'https://dashscope.aliyuncs.com/api/v1'
DIMENSIONS = {64, 128, 256, 512, 768, 1024, 1536, 2048}


def dense_provider():
    """Select the evidence route using the same private env file as generation."""
    local = dotenv_values(ENV_FILE, encoding='utf-8-sig', interpolate=False) if ENV_FILE is not None and ENV_FILE.exists() else {}
    value = os.environ.get('BJUT_DENSE_PROVIDER', local.get('BJUT_DENSE_PROVIDER') or 'local').strip()
    if value not in {'local', 'bailian'}:
        raise EmbeddingError('embedding_provider_invalid')
    return value


class EmbeddingError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)  # Fixed codes only: no provider body, URL or credential.


@dataclass(frozen=True)
class EmbeddingSettings:
    api_key: str = field(default='', repr=False)
    enabled: bool = False
    model: str = MODEL
    dimensions: int = 1024
    region: str = 'cn-beijing'
    base_url: str = BASE_URL
    min_similarity: float = 0.55
    space_id: str = ''
    source_scope: str = ''

    @classmethod
    def load(cls):
        local = dotenv_values(ENV_FILE, encoding='utf-8-sig', interpolate=False) if ENV_FILE is not None and ENV_FILE.exists() else {}
        def value(name, default=''):
            return os.environ.get(name, local.get(name) or default).strip()
        try:
            return cls(api_key=value('BJUT_EMBEDDING_API_KEY') or value('DASHSCOPE_API_KEY'),
                       enabled=value('BJUT_EMBEDDING_ENABLED','false').lower() == 'true',
                       model=value('BJUT_EMBEDDING_MODEL',MODEL),
                       dimensions=int(value('BJUT_EMBEDDING_DIMENSIONS','1024')),
                       region=value('BJUT_EMBEDDING_REGION','cn-beijing'),
                       base_url=value('BJUT_EMBEDDING_BASE_URL',BASE_URL),
                       min_similarity=float(value('BJUT_EMBEDDING_MIN_SIMILARITY','0.55')))
        except (ValueError,TypeError):
            raise EmbeddingError('embedding_config_invalid') from None

    def validate(self):
        if not self.enabled:
            raise EmbeddingError('embedding_disabled')
        if not self.api_key or self.api_key in {'replace-locally','your-key'}:
            raise EmbeddingError('embedding_not_configured')
        if (self.model != MODEL or self.dimensions not in DIMENSIONS or self.region != 'cn-beijing'
                or not np.isfinite(self.min_similarity) or not 0.0 < self.min_similarity < 1.0
                or not re.fullmatch(r'https://(?:dashscope\.aliyuncs\.com|[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)/api/v1',self.base_url)):
            raise EmbeddingError('embedding_config_invalid')

    def namespace(self):
        # Separate providers/regions/roles and preprocessing revisions, never secret values.
        values=['bailian-dense-v1',self.model,self.dimensions,self.region,self.base_url]
        if self.space_id:
            values.extend(['space',self.space_id,'source_scope',self.source_scope,'chunk-text-v2-meeting-redacted'])
        return json.dumps(values,separators=(',',':'))


def unit_vector(value, dimensions):
    if (not isinstance(value,list) or len(value) != dimensions
            or any(type(v) not in (float,int) for v in value)):
        raise EmbeddingError('embedding_invalid_vector')
    vector = np.array(value,dtype=np.float64)
    norm = np.linalg.norm(vector)
    if not np.all(np.isfinite(vector)) or not np.isfinite(norm) or norm < 1e-12:
        raise EmbeddingError('embedding_invalid_vector')
    return vector / norm


@dataclass
class EmbeddingReply:
    vectors: list
    usage: dict


class EmbeddingClient:
    def __init__(self, settings=None, transport=None, *, target=None):
        self.settings = settings or EmbeddingSettings.load()
        self.transport = transport
        self.target = target

    def embed(self, texts, *, text_type):
        texts=tuple(texts)  # Bind validation/accounting/wire to the same immutable strings.
        if self.settings.space_id:
            if self.target is None:
                raise EmbeddingError('embedding_scope_missing')
            from security.cloud_embedding import approved_send
            with approved_send(self.target, texts, text_type, self.settings):
                return self._embed(texts, text_type=text_type)
        return self._embed(texts, text_type=text_type)

    def _embed(self, texts, *, text_type):
        from security.data_domains import require_egress
        require_egress('embedding_document' if text_type == 'document' else 'embedding_query')
        if os.environ.get('BJUT_PROVIDER_CALLS_ALLOWED', 'true').lower() != 'true':
            if (os.environ.get('BJUT_M62_REAL_MODE', '').lower() == 'true'
                    and os.environ.get('BJUT_M62_PROVIDER_AUTHORIZED', '').lower() != 'true'):
                raise EmbeddingError('m62_authorization_required')
            raise EmbeddingError('embedding_calls_disabled')
        settings = self.settings
        settings.validate()
        # Validate all local constraints before reserving or sending a provider request.
        if (text_type not in {'query','document'} or not 1 <= len(texts) <= 10
                or any(not isinstance(t,str) or not t.strip() or len(t.encode('utf-8')) > 8000 for t in texts)):
            raise EmbeddingError('embedding_input_limit')
        rag = _rag_budget(self.target)
        try:
            reservation = (rag.reserve('embedding', text_type, payload_bytes=sum(len(t.encode('utf-8')) for t in texts),
                                       units=len(texts), model=settings.model) if rag else
                           reserve_embedding(texts, text_type, settings.model, settings.region))
        except Exception as error:
            if isinstance(error, M62BudgetError) or hasattr(error, 'code'):
                raise EmbeddingError(error.code) from None
            raise
        # UTF-8 bytes upper-bound tokens conservatively; never truncate source conditions.
        try:
            from agent.rag_steps import timeout_seconds, response_deadline
            limit = 60 if text_type == 'document' else 8
            with httpx.Client(timeout=httpx.Timeout(timeout_seconds(limit),connect=min(3,timeout_seconds(limit)),write=min(5,timeout_seconds(limit)),pool=min(3,timeout_seconds(limit))),follow_redirects=False,
                              trust_env=False,transport=self.transport) as client:
                if settings.space_id:
                    from security.cloud_embedding import validate_payload
                    validate_payload(self.target,texts,text_type,settings)
                require_egress('embedding_document' if text_type == 'document' else 'embedding_query')
                with client.stream('POST',settings.base_url+'/services/embeddings/text-embedding/text-embedding',
                                   headers={'Authorization':'Bearer '+settings.api_key},
                                   json={'model':settings.model,'input':{'texts':texts},
                                         'parameters':{'text_type':text_type,'dimension':settings.dimensions,'output_type':'dense'}}) as response:
                    if response.status_code != 200:
                        raise EmbeddingError({401:'embedding_auth_failed',403:'embedding_access_denied',429:'embedding_rate_limited'}.get(response.status_code,'embedding_unavailable'))
                    raw=bytearray()
                    with response_deadline(response):
                        for part in response.iter_bytes():
                            timeout_seconds(limit)
                            raw.extend(part)
                            if len(raw)>2_000_000:raise EmbeddingError('embedding_invalid_response')
            data=json.loads(raw)
            items=data['output']['embeddings']
            if not isinstance(items,list) or len(items)!=len(texts):raise EmbeddingError('embedding_invalid_response')
            indexed={}
            for item in items:
                i=item['text_index']
                if type(i) is not int or not 0<=i<len(texts) or i in indexed:raise EmbeddingError('embedding_invalid_response')
                indexed[i]=unit_vector(item['embedding'],settings.dimensions)
            usage=data.get('usage',{})
            usage={k:v for k,v in usage.items() if k in {'total_tokens'} and type(v) is int and v>=0} if isinstance(usage,dict) else {}
            if reservation is not None and rag:
                try:
                    rag.settle(reservation, input_tokens=usage.get('total_tokens'))
                except Exception as error:
                    raise EmbeddingError(getattr(error, 'code', 'embedding_budget_unavailable')) from None
            elif reservation is not None:
                try:
                    settle_request(reservation, input_tokens=usage.get('total_tokens'))
                except M62BudgetError:
                    raise EmbeddingError('m62_budget_unavailable') from None
            return EmbeddingReply([indexed[i] for i in range(len(texts))],usage)
        except EmbeddingError:
            if reservation is not None and rag:
                rag.uncertain(reservation)
            else:
                mark_uncertain(reservation)
            raise
        except httpx.TimeoutException:
            if reservation is not None and rag: rag.uncertain(reservation)
            else: mark_uncertain(reservation)
            raise EmbeddingError('embedding_timeout') from None
        except httpx.HTTPError:
            if reservation is not None and rag: rag.uncertain(reservation)
            else: mark_uncertain(reservation)
            raise EmbeddingError('embedding_unavailable') from None
        except (ValueError,KeyError,TypeError,IndexError) as error:
            if isinstance(error,EmbeddingError):raise
            if reservation is not None and rag: rag.uncertain(reservation)
            else: mark_uncertain(reservation)
            raise EmbeddingError('embedding_invalid_response') from None
