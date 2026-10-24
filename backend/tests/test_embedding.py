"""Transport and cache failure contracts. Synthetic vectors do not measure model quality."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
import numpy as np
from fastapi.testclient import TestClient

from embedding_client import EmbeddingClient,EmbeddingSettings,EmbeddingError,EmbeddingReply,unit_vector
from ingestion import DocumentInput,import_documents
from retrieval import build_index,search,prepare_embeddings,load_snapshot,validate_evidence,semantic_relevant,IndexUnavailable
from vector_cache import chunk_key,sync_index
from llm_client import ModelReply
from qa import ask
from main import create_app
from storage import connect


class ClientTest(unittest.TestCase):
    def setUp(self):self.settings=EmbeddingSettings(api_key='fixture-secret',enabled=True,dimensions=64)

    def response(self,n=1):
        return {'output':{'embeddings':[{'text_index':i,'embedding':[1.0]+[0.0]*63} for i in reversed(range(n))]},'usage':{'total_tokens':11,'secret':'ignored'}}

    def test_bounded_native_payload_roles_order_and_usage(self):
        calls=[]
        def handler(r):
            calls.append(json.loads(r.content));self.assertEqual(str(r.url),self.settings.base_url+'/services/embeddings/text-embedding/text-embedding')
            return httpx.Response(200,json=self.response(2))
        client=EmbeddingClient(self.settings,httpx.MockTransport(handler))
        for kind in ('query','document'):
            reply=client.embed(['原文一','原文二'],text_type=kind)
            self.assertEqual(reply.usage,{'total_tokens':11});self.assertEqual(len(reply.vectors),2)
            self.assertEqual(calls[-1]['parameters'],{'text_type':kind,'dimension':64,'output_type':'dense'})
        self.assertNotIn('fixture-secret',repr(self.settings))

    def test_disabled_region_endpoint_model_dimension_and_threshold(self):
        for change in ({'enabled':False},{'api_key':''},{'region':'us-east-1'},{'model':'other'},
                       {'dimensions':12},{'base_url':'https://example.com/api/v1'}, {'min_similarity':float('nan')}):
            with self.subTest(change=change),self.assertRaises(EmbeddingError):
                EmbeddingClient(replace(self.settings,**change)).embed(['x'],text_type='query')

    def test_limits_checked_before_request(self):
        def forbidden(r):raise AssertionError('network forbidden')
        for values,kind in (([], 'query'),(['x']*11,'document'),(['中'*3000],'document'),(['x'],'invalid')):
            with self.assertRaises(EmbeddingError):EmbeddingClient(self.settings,httpx.MockTransport(forbidden)).embed(values,text_type=kind)

    def test_timeout_rate_limit_redirect_and_failure_are_sanitized_no_retry(self):
        for code in (429,500,302,'timeout'):
            calls=[]
            def handler(r):
                calls.append(1)
                if code=='timeout':raise httpx.ReadTimeout('fixture-secret')
                return httpx.Response(code,text='fixture-secret',headers={'location':'https://example.com'})
            with self.assertRaises(EmbeddingError) as error:
                EmbeddingClient(self.settings,httpx.MockTransport(handler)).embed(['原文'],text_type='query')
            self.assertEqual(len(calls),1);self.assertNotIn('fixture-secret',str(error.exception))
            self.assertEqual(error.exception.code,'embedding_timeout' if code=='timeout' else 'embedding_rate_limited' if code==429 else 'embedding_unavailable')

    def test_illegal_nan_inf_bool_zero_wrong_dimension_and_duplicate_index(self):
        variants=[[0.0]*64,[float('nan')]*64,[float('inf')]*64,[True]*64,[1.0]*63,['1']*64]
        for vector in variants:
            with self.assertRaises(EmbeddingError):unit_vector(vector,64)
        for bad in ({'output':{'embeddings':[{'text_index':0,'embedding':[1.0]*64}]*2}}, {'output':{'embeddings':[]}}, {'bad':'fixture-secret'}):
            with self.assertRaises(EmbeddingError):
                EmbeddingClient(self.settings,httpx.MockTransport(lambda r:httpx.Response(200,json=bad))).embed(['x','y'],text_type='query')

    def test_dotenv_and_process_precedence_without_interpolation(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'data') as temp:
            env=Path(temp)/'.env';env.write_text('BJUT_EMBEDDING_ENABLED=true\nDASHSCOPE_API_KEY=fixture-local\nBJUT_EMBEDDING_DIMENSIONS=256\n','utf-8')
            with patch('embedding_client.ENV_FILE',env),patch.dict('os.environ',{'BJUT_EMBEDDING_DIMENSIONS':'64','BJUT_EMBEDDING_API_KEY':'fixture-dedicated'},clear=True):
                settings=EmbeddingSettings.load();settings.validate()
                self.assertEqual(settings.dimensions,64);self.assertEqual(settings.api_key,'fixture-dedicated')


class FakeEmbedding:
    def __init__(self):
        self.settings=EmbeddingSettings(api_key='fixture',enabled=True,dimensions=64,min_similarity=0.55)
        self.calls=[];self.failure=None
    def embed(self,texts,*,text_type):
        self.calls.append((text_type,texts))
        if self.failure:raise EmbeddingError(self.failure)
        # All vectors identical deliberately: high similarity must not bypass scope/evidence gates.
        return EmbeddingReply([np.array([1.0]+[0.0]*63) for _ in texts],{'total_tokens':len(texts)})


class HybridTest(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[1]
        self.temp=TemporaryDirectory(dir=root/'data');self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'test.sqlite3'
        seed=json.loads((root/'seed/official_documents.json').read_text('utf-8'))
        import_documents([DocumentInput.model_validate(d) for d in seed],self.db)
        self.fake=FakeEmbedding();build_index(self.db,embedding_client=self.fake)

    def execute(self,sql,params=()):
        with closing(connect(self.db)) as c,c:c.execute(sql,params)

    def test_unknown_tokens_reach_query_embedding_intact_and_no_more_than_five(self):
        q='1105报考点网上报名啥时候起止'
        result=search(q,self.db,embedding_client=self.fake)
        self.assertEqual(result['retrieval_mode'],'hybrid');self.assertTrue(result['hits']);self.assertLessEqual(len(result['hits']),5)
        self.assertEqual(self.fake.calls[-1],('query',[q]))
        self.assertEqual(len({h['chunk_id'] for h in result['hits']}),len(result['hits']))
        self.assertTrue(all('报名时间' in h['excerpt'] or '截止' in h['excerpt'] for h in result['hits']))

    def test_identical_high_similarity_does_not_override_eight_protection_cases(self):
        qs=['1106报考点网上报名时间','99999报考点网上报名时间','2025年硕士研究生报名时间','今年1105报考点报名时间',
            '我不是应届毕业生，能选1105吗','北工大宿舍空调电费怎么交','今天食堂红烧肉多少钱','北京工业大学量子猫咖预约']
        for q in qs:self.assertEqual(search(q,self.db,embedding_client=self.fake)['hits'],[],q)

    def test_cached_query_survives_new_client_and_concurrent_requests(self):
        q='1105报考点网上报名起止时间'
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:search(q,self.db,embedding_client=self.fake),range(4)))
        self.assertEqual(sum(kind=='query' for kind,_ in self.fake.calls),1)
        fresh=FakeEmbedding();r=search(q,self.db,embedding_client=fresh)
        self.assertFalse(fresh.calls);self.assertTrue(r['embedding_usage']['query_cached'])
        self.assertTrue(all(r['hits']==item['hits'] for item in results))

    def test_model_dimension_region_and_preprocess_namespace_invalidates(self):
        for changes in ({'dimensions':128},{'base_url':'https://ws.cn-beijing.maas.aliyuncs.com/api/v1'}):
            other=FakeEmbedding();other.settings=replace(other.settings,**changes)
            r=search('1105报考点网上报名时间',self.db,embedding_client=other)
            self.assertEqual(r['retrieval_mode'],'bm25');self.assertFalse(other.calls)

    def test_rebuild_reuses_vectors_but_id_reuse_never_matches_stale_content(self):
        first=len(self.fake.calls);build_index(self.db,embedding_client=self.fake);self.assertEqual(first,len(self.fake.calls))
        state,docs,rows,_=load_snapshot(self.db);original=chunk_key(rows[0]);row=dict(rows[0]);row['body']+='变化'
        self.assertNotEqual(original,chunk_key(row));row=dict(rows[0]);row['page_number']=3;self.assertNotEqual(original,chunk_key(row))
        d=DocumentInput.model_validate({k:docs[1][k] for k in ('title','body','url','published_at')})
        d=d.model_copy(update={'body':d.body+'\n\n独立的新段落内容。'})
        self.execute('UPDATE documents SET body=?,content_fingerprint=? WHERE id=1',(d.body,d.fingerprint()))
        self.fake.failure='embedding_timeout'
        result=build_index(self.db,embedding_client=self.fake)
        self.assertEqual(result['embedding']['status'],'degraded')
        r=search('1105报考点网上报名时间',self.db,embedding_client=self.fake)
        self.assertEqual(r['retrieval_mode'],'bm25');self.assertTrue(r['hits'])

    def test_timeout_rate_limit_and_illegal_query_vectors_degrade_valid_bm25(self):
        for error in ('embedding_timeout','embedding_rate_limited','embedding_invalid_vector'):
            self.fake.failure=error
            self.execute("DELETE FROM embedding_cache WHERE kind='query'")
            r=search('1105报考点网上报名时间',self.db,embedding_client=self.fake)
            self.assertEqual(r['retrieval_mode'],'bm25');self.assertEqual(r['embedding_status'],error);self.assertTrue(r['hits'])
            self.assertIn('降级',r['message'])

    def test_corrupt_or_missing_vectors_degrade_without_network(self):
        self.execute("UPDATE embedding_cache SET vector_json='[0]' WHERE kind='document'")
        before=len(self.fake.calls);r=search('1105报考点网上报名时间',self.db,embedding_client=self.fake)
        self.assertEqual(r['embedding_status'],'embedding_cache_invalid');self.assertEqual(before,len(self.fake.calls))
        prepare_embeddings(self.db,self.fake)
        self.execute("DELETE FROM embedding_cache WHERE kind='document' AND cache_key=(SELECT cache_key FROM embedding_cache LIMIT 1)")
        r=search('1105报考点网上报名时间',self.db,embedding_client=self.fake)
        self.assertEqual(r['retrieval_mode'],'bm25')

    def test_source_and_index_failure_still_blocks_before_embedding(self):
        before=len(self.fake.calls);self.execute("UPDATE chunks SET body='失效'")
        with self.assertRaises(IndexUnavailable):search('1105报考点网上报名时间',self.db,embedding_client=self.fake)
        self.assertEqual(before,len(self.fake.calls))

    def test_source_change_during_query_embedding_blocks_return(self):
        old=self.fake.embed
        def mutate(texts,*,text_type):
            reply=old(texts,text_type=text_type)
            if text_type=='query':self.execute('UPDATE documents SET enabled=0')
            return reply
        self.fake.embed=mutate
        with self.assertRaises(IndexUnavailable):search('1105报考点网上报名时间',self.db,embedding_client=self.fake)

    def test_generation_rechecks_locally_even_if_query_embedding_later_fails(self):
        class Model:
            def generate(inner,messages):
                self.fake.failure='embedding_timeout'
                return ModelReply(json.dumps({'paragraphs':[{'text':'模拟日期答复','source_ids':[1]}],'unknowns':[]}),{},'fixture')
        with patch('retrieval.EmbeddingClient',return_value=self.fake),patch('vector_cache.EmbeddingClient',return_value=self.fake):
            r=ask('1105报考点网上报名时间',self.db,Model())
        self.assertEqual(r['status'],'ok');self.assertEqual(sum(kind=='query' for kind,_ in self.fake.calls),1)
        validate_evidence(r['retrieval'],self.db)

    def test_faq_does_not_touch_embeddings_even_when_enabled(self):
        from faqs import FAQInput,prepare_faqs
        seed=Path(__file__).resolve().parents[1]/'seed/official_faqs.json'
        prepare_faqs([FAQInput.model_validate(d) for d in json.loads(seed.read_text('utf-8'))],self.db)
        with patch('embedding_client.EmbeddingClient.embed',side_effect=AssertionError('forbidden')):
            with TestClient(create_app(self.db)) as client:
                self.assertEqual(client.get('/api/faqs/1').status_code,200)

    def test_rebuild_sql_failure_blocks_old_index_even_with_valid_vectors(self):
        self.execute("CREATE TRIGGER fail BEFORE INSERT ON chunks BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(IndexUnavailable):build_index(self.db,embedding_client=self.fake)
        with self.assertRaises(IndexUnavailable):search('报名时间',self.db,embedding_client=self.fake)
        self.execute('DROP TRIGGER fail');build_index(self.db,embedding_client=self.fake)
        self.assertTrue(search('1105报考点网上报名时间',self.db,embedding_client=self.fake)['hits'])

    def test_existing_web_import_confirm_builds_semantic_index(self):
        from web_import import ImportService,ArticleFetcher
        html='<html><head><title>公开资料核验通知</title></head><body><article><h1>公开资料核验通知</h1><p>紫杉资料核验用于验证官网导入确认后，关键词和语义索引一起建立并保留真实来源正文。此为隔离测试内容。请逐段核对资料正文与来源信息，索引成功并不等于现实学校发布了测试通知，也不证明实际向量模型的检索效果。</p></article></body></html>'
        fetcher=ArticleFetcher(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/html'},stream=httpx.ByteStream(html.encode()))),resolver=lambda host:['8.8.8.8'],min_interval=0)
        service=ImportService(self.db,fetcher=fetcher,index_builder=lambda db:build_index(db,embedding_client=self.fake))
        p=service.preview('https://www.bjut.edu.cn/info/9999/8888.htm');result=service.confirm(p['preview_id'])
        self.assertEqual(result['status'],'saved');self.assertEqual(search('紫杉资料核验',self.db,embedding_client=self.fake)['retrieval_mode'],'hybrid')

    def test_temporal_paraphrase_verbs_do_not_require_exact_body_wording(self):
        _,docs,rows,_=load_snapshot(self.db)
        row=next(r for r in rows if '网上报名时间为2026年10月15日' in r['body'])
        for query,rare in [('1105考点的网报啥时候开始啥时候结束呀',{'网报'}),('1105报考点网上报名每天开放到几点',{'开放'})]:
            self.assertTrue(semantic_relevant(query,row,docs[2],0.70,0.55,rare))

    def test_exact_distinctive_subject_discount_is_bounded_and_keeps_unknown_topic(self):
        row={'body':'海棠目录核验口令为白鹭。','context':''}
        self.assertTrue(semantic_relevant('PDF提到白鹭的相关内容',row,{'title':'文字核验'},0.48,0.55,{'白鹭'}))
        self.assertFalse(semantic_relevant('PDF提到白鹭的相关内容',row,{'title':'文字核验'},0.44,0.55,{'白鹭'}))
        self.assertFalse(semantic_relevant('白鹭宿舍空调电费',row,{'title':'文字核验'},0.99,0.55,{'白鹭'}))

    def test_text_markdown_pdf_confirm_failure_recovery_keeps_originals_and_pages(self):
        from file_import import FileImportService
        from storage import get_document
        from file_documents import read_original
        service=FileImportService(self.db,index_builder=lambda db:build_index(db,embedding_client=self.fake))
        for name,raw,word,page in [('fixture.txt','紫杉档案核验用于上传资料的索引和原件测试。'.encode(),'紫杉',None),
                                   ('fixture.md','# 枫杨说明\n\n枫杨目录核验用于Markdown纯文本原件与索引测试。'.encode(),'枫杨',None),
                                   ('fixture.pdf',(Path(__file__).parent/'fixtures/pdf/中文分页核验-20240101.pdf').read_bytes(),'海棠',3)]:
            self.fake.failure='embedding_rate_limited';p=service.preview(name,raw);saved=service.confirm(p['preview_id'])
            self.assertEqual(saved['status'],'saved');self.assertIn('语义索引暂不可用',saved['message'])
            self.assertEqual(read_original(get_document(self.db,saved['document_id']),self.db),raw)
            self.assertTrue(search(word,self.db,embedding_client=self.fake)['hits'])
            self.fake.failure=None;self.assertEqual(prepare_embeddings(self.db,self.fake)['status'],'ready')
            h=next(h for h in search(word,self.db,embedding_client=self.fake)['hits'] if h['document_id']==saved['document_id'])
            self.assertEqual(h['page_number'],page)
        # Adding another file containing the generic "档案核验" must not displace an explicit subject.
        hits=search('紫杉档案核验',self.db,embedding_client=self.fake)['hits']
        self.assertTrue(hits);self.assertTrue(all('紫杉' in h['excerpt'] for h in hits))


if __name__=='__main__':unittest.main()
