"""One bounded Bailian JSON request. No SDK retries, secrets or provider bodies in logs."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re

from dotenv import dotenv_values
import httpx
from persistence.m62_budget import M62BudgetError, mark_uncertain, reserve_answer, settle_request

MODEL = 'qwen-flash-2025-07-28'
SUPPORTED_MODELS = frozenset({MODEL, 'deepseek-v4-pro-0813',
                              'deepseek-v4.1-flash'})
BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
ENV_FILE = Path(os.environ['BJUT_ENV_FILE']) if os.environ.get('BJUT_ENV_FILE') else None

MESSAGES = {
    'cloud_batch_authorization_required':'本批次云检索及模型调用尚未获得独立授权，请先确认本机授权清单。',
    'cloud_batch_budget_exhausted':'本批次云检索累计硬上限已达到，没有继续发送请求。',
    'model_auth_failed':'云模型鉴权失败，请在本机检查密钥与权限；没有切换模型或自动重试。',
    'model_access_denied':'云供应商拒绝访问，请检查账号／业务空间的模型权限、地域和服务开通状态；没有自动重试或切换模型。',
    'model_free_tier_exhausted':'该模型免费额度已耗尽，且供应商启用了免费额度用完即停。若同意按量付费，请在百炼控制台关闭对应开关；更换Key不会解除此限制。',
    'model_rate_limited':'云模型限流，请稍后显式重试；没有切换模型或自动重试。',
    'cloud_scope_denied':'云端隔离目标或资料策略不匹配，请核对本机配置。',
    'cloud_material_denied':'当前内容未经本批次外发授权，请求已在发送前拒绝。',
    'cloud_history_denied':'该会话含从未获云通道授权记录的历史，已在发送前拒绝。',
    'cloud_history_disabled':'该会话含旧授权批次的历史，本批次未启用历史承接；可另起会话或先在配置中启用历史承接。',
    'cloud_config_mismatch':'云端端点或明确型号与隔离目标配置不一致。',
    'model_calls_disabled':'演示副本尚未启用真实模型调用。本次仅提供检索依据；真实回答效果待另行授权验证。',
    'model_not_configured':'模型尚未配置，请在后端本地配置北京地域百炼密钥后重试。',
    'model_config_invalid':'模型配置不匹配，请核对北京地域、受支持的端点和已支持的模型ID。',
    'model_timeout':'模型响应超时，本次未展示生成答案；可查看检索依据或重试。',
    'model_unavailable':'模型调用失败，请检查后端本地的地域、权限、额度或网络后重试。',
    'invalid_citations':'模型回答格式或引用校验未通过，本次未展示生成答案。',
    'model_output_truncated':'模型输出未完成，本次未展示不完整的结果。',
    'model_response_invalid':'模型服务返回结果不完整或格式异常，本次未展示生成答案。',
    'answer_format_invalid':'模型回答结构不符合约定，本次未展示生成答案，请重试。',
    'answer_missing_citation':'回答段落缺少可核实引用，本次未展示无法核实的内容。',
    'answer_unknown_citation':'回答引用了不存在的证据编号，本次未展示无法核实的内容。',
    'answer_evidence_unverified':'回答所依据的原文定位已失效，本次未展示生成答案。',
    'sources_changed':'依据在处理期间变化或已失效，本次回答已作废，请重新提问。',
    'm62_authorization_required':'M6.2真实调用尚未授权，本次没有发出请求。',
    'm62_budget_exhausted':'M6.2真实调用已达到本批次预算或请求上限。',
    'm62_budget_payload_limit':'M6.2请求正文超过本批次预设上限，本次没有发出请求。',
    'm62_model_region_mismatch':'M6.2模型或地域与本批次授权配置不一致。',
    'm62_scope_violation':'M6.2只允许本批次固定资料与问题；本次请求未发送。',
    'm62_budget_unavailable':'M6.2调用账本不可用，本次请求已停止。',
    'm62_budget_settlement_failed':'M6.2调用账本结算失败；本次请求已记为不确定且不会自动重试。',
}


class ModelError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES.get(code, code))


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    model: str = MODEL
    base_url: str = BASE_URL
    region: str = 'cn-beijing'

    @classmethod
    def load(cls):
        # Interpolation off: never expand unrelated environment secrets into values.
        local = dotenv_values(ENV_FILE, encoding='utf-8-sig', interpolate=False) if ENV_FILE is not None and ENV_FILE.exists() else {}
        def value(name, default=''):
            return os.environ.get(name, local.get(name) or default).strip()
        settings = cls(value('DASHSCOPE_API_KEY'), value('BJUT_MODEL', MODEL),
                       value('BJUT_MODEL_BASE_URL', BASE_URL), value('BJUT_MODEL_REGION','cn-beijing'))
        settings.validate()
        return settings

    def validate(self):
        if not self.api_key or self.api_key in {'replace-locally', 'your-key'}:
            raise ModelError('model_not_configured')
        if (self.region != 'cn-beijing' or self.model not in SUPPORTED_MODELS
                or not re.fullmatch(r'https://(?:dashscope\.aliyuncs\.com|[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)/compatible-mode/v1', self.base_url)):
            raise ModelError('model_config_invalid')


@dataclass
class ModelReply:
    content: str
    usage: dict
    model: str


class BailianClient:
    def __init__(self, settings: Settings | None = None, transport=None, *, timeout_seconds=25, max_tokens=1500):
        self.settings = settings
        self.transport = transport
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens

    def generate(self, messages: list[dict]) -> ModelReply:
        from security.data_domains import require_egress
        require_egress('model')
        if os.environ.get('BJUT_PROVIDER_CALLS_ALLOWED', 'true').lower() != 'true':
            if (os.environ.get('BJUT_M62_REAL_MODE', '').lower() == 'true'
                    and os.environ.get('BJUT_M62_PROVIDER_AUTHORIZED', '').lower() != 'true'):
                raise ModelError('m62_authorization_required')
            raise ModelError('model_calls_disabled')
        settings = self.settings or Settings.load()
        settings.validate()
        max_tokens = self.max_tokens
        if (type(max_tokens) is not int or not 1 <= max_tokens <= 8192
                or not isinstance(self.timeout_seconds, (int, float)) or not 1 <= self.timeout_seconds <= 180):
            raise ModelError('model_config_invalid')
        try:
            reservation = reserve_answer(messages, settings.model, settings.region, max_tokens)
        except M62BudgetError as error:
            raise ModelError(error.code) from None
        try:
            with httpx.Client(timeout=httpx.Timeout(self.timeout_seconds, connect=5, write=10, pool=5),
                              follow_redirects=False, trust_env=False, transport=self.transport) as client:
                require_egress('model')
                with client.stream('POST', settings.base_url + '/chat/completions',
                                   headers={'Authorization':'Bearer ' + settings.api_key},
                                   json={'model':settings.model, 'messages':messages, 'stream':False,
                                         'enable_thinking':False, 'enable_search':False,
                                         'response_format':{'type':'json_object'},
                                         'temperature':0.1, 'max_tokens':max_tokens}) as response:
                    if response.status_code != 200:
                        raise ModelError('model_unavailable')
                    body = bytearray()
                    for part in response.iter_bytes():
                        body.extend(part)
                        if len(body) > 128_000:
                            raise ModelError('invalid_citations')
            data = json.loads(body)
            choice = data['choices'][0]
            content = choice['message']['content']
            if choice['finish_reason'] != 'stop' or not isinstance(content,str) or not content.strip():
                raise ModelError('invalid_citations')
            raw_usage = data.get('usage')
            if not isinstance(raw_usage,dict):
                raw_usage = {}
            usage = {k:v for k,v in raw_usage.items() if k in {'prompt_tokens','completion_tokens','total_tokens'} and type(v) is int and v >= 0}
            if reservation is not None:
                try:
                    settle_request(reservation, input_tokens=usage.get('prompt_tokens'),
                                   output_tokens=usage.get('completion_tokens'))
                except M62BudgetError:
                    raise ModelError('m62_budget_settlement_failed') from None
            return ModelReply(content,usage,settings.model)
        except ModelError:
            mark_uncertain(reservation)
            raise
        except httpx.TimeoutException:
            mark_uncertain(reservation)
            raise ModelError('model_timeout') from None
        except httpx.HTTPError:
            mark_uncertain(reservation)
            raise ModelError('model_unavailable') from None
        except (KeyError,IndexError,TypeError,ValueError) as error:
            if isinstance(error,ModelError):
                raise
            mark_uncertain(reservation)
            raise ModelError('invalid_citations') from None
