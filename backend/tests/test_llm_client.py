"""Provider transport is simulated here; these tests never contact Bailian."""
import json
import unittest
from unittest.mock import patch

import httpx
from integrations.llm_client import BailianClient, ModelError, Settings, MODEL


class ClientTest(unittest.TestCase):
    def test_supported_model_is_sent_without_enabling_tools(self):
        selected = 'deepseek-v4.1-flash'
        seen = []
        def handler(request):
            payload = json.loads(request.content)
            seen.append(payload)
            self.assertEqual(payload['model'], selected)
            self.assertEqual(payload['response_format'], {'type': 'json_object'})
            self.assertFalse(payload['enable_thinking'])
            self.assertFalse(payload['enable_search'])
            self.assertFalse(payload['stream'])
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]})
        client = BailianClient(Settings('simulated-key', model=selected), httpx.MockTransport(handler))
        self.assertEqual(client.generate([{'role': 'system', 'content': 'JSON'}]).model, selected)
        self.assertEqual(len(seen), 1)

    def test_one_bounded_json_request_and_usage_allowlist(self):
        requests = []
        def handler(request):
            requests.append(request)
            body = json.loads(request.content)
            self.assertEqual(body['model'],MODEL)
            self.assertFalse(body['enable_search'])
            self.assertFalse(body['enable_thinking'])
            self.assertFalse(body['stream'])
            self.assertEqual(body['response_format'],{'type':'json_object'})
            self.assertEqual(body['max_tokens'],1500)
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}],
                'usage':{'prompt_tokens':120,'completion_tokens':30,'total_tokens':150,'secret':'must not pass through'}})
        client = BailianClient(Settings('simulated-key'),httpx.MockTransport(handler))
        result = client.generate([{'role':'system','content':'JSON'}])
        self.assertEqual(result.usage,{'prompt_tokens':120,'completion_tokens':30,'total_tokens':150})
        self.assertEqual(len(requests),1)
        self.assertEqual(str(requests[0].url),'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions')
        self.assertNotIn('simulated-key',repr(client.settings))

    def test_config_validation_blocks_wrong_region_model_endpoint_and_missing_key(self):
        for settings,code in [(Settings(''),'model_not_configured'),
            (Settings('simulated',region='ap-southeast-1'),'model_config_invalid'),
            (Settings('simulated',model='unpriced-model'),'model_config_invalid'),
            (Settings('simulated',base_url='https://example.com/compatible-mode/v1'),'model_config_invalid')]:
            with self.assertRaises(ModelError) as error:
                BailianClient(settings,httpx.MockTransport(lambda _:self.fail('Must not request'))).generate([])
            self.assertEqual(error.exception.code,code)
        Settings('simulated',base_url='https://workspace123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1').validate()

    def test_provider_errors_redirects_timeouts_are_sanitized_without_retry(self):
        for status in [301,401,403,429,500]:
            calls=[]
            def handler(request):
                calls.append(request)
                return httpx.Response(status,headers={'location':'https://example.com'},text='sensitive-provider-body')
            with self.assertRaises(ModelError) as error:
                BailianClient(Settings('simulated-key'),httpx.MockTransport(handler)).generate([])
            self.assertEqual(error.exception.code,'model_unavailable')
            self.assertNotIn('sensitive-provider-body',str(error.exception))
            self.assertEqual(len(calls),1)
        for exception in [httpx.ReadTimeout('sensitive-provider-body'),httpx.ConnectError('sensitive-provider-body')]:
            def handler(request):
                raise exception
            with self.assertRaises(ModelError) as error:
                BailianClient(Settings('simulated-key'),httpx.MockTransport(handler)).generate([])
            self.assertNotIn('sensitive-provider-body',str(error.exception))
            self.assertIn(error.exception.code,['model_timeout','model_unavailable'])

    def test_malformed_truncated_and_oversized_provider_responses_fail_closed(self):
        replies = [httpx.Response(200,text='invalid JSON'), httpx.Response(200,json={'choices':[]}),
            httpx.Response(200,json={'choices':[{'finish_reason':'length','message':{'content':'{}'}}]}),
            httpx.Response(200,content=b'x'*128001)]
        for reply in replies:
            with self.assertRaises(ModelError) as error:
                BailianClient(Settings('simulated-key'),httpx.MockTransport(lambda _:reply)).generate([])
            self.assertEqual(error.exception.code,'invalid_citations')
        reply = httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}],'usage':'malformed'})
        result = BailianClient(Settings('simulated-key'),httpx.MockTransport(lambda _:reply)).generate([])
        self.assertEqual(result.usage,{})

    def test_local_dotenv_does_not_expand_or_override_process_configuration(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        backend = Path(__file__).resolve().parents[1]
        with TemporaryDirectory(dir=backend/'data') as folder:
            path = Path(folder)/'.env'
            path.write_text('DASHSCOPE_API_KEY=simulated-local\n',encoding='utf-8')
            with patch('integrations.llm_client.ENV_FILE',path),patch.dict('os.environ',{'DASHSCOPE_API_KEY':'simulated-process'},clear=True):
                settings = Settings.load()
                self.assertEqual(settings.api_key,'simulated-process')
            self.assertEqual(path.read_text(encoding='utf-8'),'DASHSCOPE_API_KEY=simulated-local\n')


if __name__ == '__main__':
    unittest.main()
