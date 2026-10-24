"""M4 uses isolated official data; model responses below are explicitly simulated."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from fastapi.testclient import TestClient
from ingestion import DocumentInput, import_documents
from retrieval import build_index, search
from storage import connect
from main import create_app
from llm_client import ModelReply, ModelError
from qa import ask

QUESTIONS = [
    '我想知道2027年非全日制研究生的报考条件是什么？',
    '请问1105报考点具体什么时候报名？',
    '2027年硕士研究生报名时间是几点到几点',
]


class QATest(unittest.TestCase):
    def setUp(self):
        backend = Path(__file__).resolve().parents[1]
        self.temp = TemporaryDirectory(dir=backend / 'data')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'test.sqlite3'
        seed = json.loads((backend / 'seed/official_documents.json').read_text(encoding='utf-8'))
        import_documents([DocumentInput.model_validate(d) for d in seed], self.db)
        build_index(self.db)
        self.client = Mock()
        self.client.generate.return_value = ModelReply(
            content=json.dumps({'paragraphs':[{'text':'模拟回答：请按原文核对报名时间。','source_ids':[1]}], 'unknowns':[]}, ensure_ascii=False),
            usage={'prompt_tokens':100,'completion_tokens':30,'total_tokens':130}, model='simulated')

    def execute(self, sql):
        with closing(connect(self.db)) as c, c:
            c.execute(sql)

    def test_colloquial_recall_preserves_constraints_and_unrelated_topics(self):
        for question in QUESTIONS:
            result = search(question, self.db)
            self.assertEqual(result['status'], 'ok', question)
        self.assertTrue(any('在职定向就业' in h['excerpt'] for h in search(QUESTIONS[0], self.db)['hits']))
        self.assertTrue(any('2026年10月15日至24日' in h['excerpt'] for h in search(QUESTIONS[2], self.db)['hits']))
        for query in ['请问2028年硕士研究生什么时候报名？','请问2026年硕士研究生报考条件是什么？',
                      '我想知道图书馆的开放时间是什么？','请问1105报考点火星户籍什么时候报名？',
                      '2027年硕士研究生宿舍空调报名时间是几点到几点',
                      '请问1106报考点什么时候报名？','请问99999招生单位非应届考生报考条件？',
                      '请问1105报考点不需要报名吗？','请问2027年未就业考生报名条件？']:
            self.assertEqual(search(query,self.db)['status'],'no_results',query)
        hits = search('请问2027年非应届考生1105报考点的要求是什么？',self.db)['hits']
        self.assertTrue(hits)
        self.assertTrue(all('非应届' in h['excerpt'] + h['context'] for h in hits))
        scoped = search('2027年黑龙江非应届考生1105报考点',self.db)['hits']
        self.assertTrue(scoped)
        self.assertTrue(all('黑龙江' in h['excerpt']+h['context'] for h in scoped))

    def test_success_maps_only_current_evidence_and_includes_original_context(self):
        result = ask(QUESTIONS[1], self.db, self.client)
        self.assertEqual(result['status'],'ok')
        self.assertEqual(result['paragraphs'][0]['source_ids'],[1])
        self.assertEqual(result['sources'][0]['citation_id'],1)
        self.assertEqual(result['sources'][0]['url'],result['retrieval']['hits'][0]['url'])
        prompt = self.client.generate.call_args.args[0]
        self.assertIn('所属上文',prompt[0]['content'])
        self.assertIn('2026年10月15日至24日',prompt[1]['content'])
        self.assertEqual(self.client.generate.call_count,1)

    def test_new_non_admissions_article_sets_its_own_evidence_scope(self):
        document = DocumentInput(title='图书馆关于2023年春季开馆的通知',
            body='2023年图书馆开放时间为每天8:00至22:00，仅为历史通知安排，请结合适用年度核对。',
            url='https://lib.bjut.edu.cn/info/1240/2028.htm', published_at='2023-02-07')
        import_documents([document], self.db)
        build_index(self.db)
        self.client.generate.return_value = ModelReply(json.dumps({'paragraphs':[
            {'text':'模拟历史通知：2023年图书馆开放时间为每天8:00至22:00。','source_ids':[1]}],
            'unknowns':[]},ensure_ascii=False),{},'simulated')
        result = ask('2023年图书馆开放时间',self.db,self.client)
        self.assertEqual(result['status'],'ok')
        self.assertEqual(result['sources'][0]['url'],document.url)
        messages = self.client.generate.call_args.args[0]
        supplied = json.loads(messages[1]['content'])['evidence']
        self.assertTrue(all(item['title']==document.title for item in supplied))
        self.assertNotIn('本资料仅涉及北京工业大学2027年招生及1105报考点',messages[0]['content'])
        self.assertIn('凡涉及1105报考点',messages[0]['content'])

    def test_no_results_index_failure_and_faq_never_call_model(self):
        result = ask('图书馆开放时间',self.db,self.client)
        self.assertEqual(result['status'],'no_results')
        self.client.generate.assert_not_called()
        from faqs import FAQInput, prepare_faqs
        seed = Path(__file__).resolve().parents[1] / 'seed/official_faqs.json'
        prepare_faqs([FAQInput.model_validate(d) for d in json.loads(seed.read_text(encoding='utf-8'))],self.db)
        self.execute("UPDATE retrieval_state SET status='failed'")
        with TestClient(create_app(self.db, model_client=self.client)) as client:
            self.assertEqual(client.post('/api/ask',json={'query':QUESTIONS[1]}).status_code,503)
            self.assertEqual(client.get('/api/faqs/1').status_code,200)
        self.client.generate.assert_not_called()

    def test_invalid_citations_and_model_output_are_not_success(self):
        outputs = [
            {'paragraphs':[{'text':'有答案','source_ids':[99]}],'unknowns':[]},
            {'paragraphs':[{'text':'无引用','source_ids':[]}],'unknowns':[]},
            {'paragraphs':[{'text':'捏造引用[99]','source_ids':[1]}],'unknowns':[]},
            {'paragraphs':[{'text':'http://invented.example','source_ids':[1]}],'unknowns':[]},
            {'paragraphs':[{'text':'有答案','source_ids':[True]}],'unknowns':[]},
            {'paragraphs':[{'text':'所有考生须上传材料并缴费','source_ids':[1]}],'unknowns':[]},
            {'paragraphs':[],'unknowns':[]},
        ]
        for output in outputs:
            self.client.generate.return_value = ModelReply(json.dumps(output),{},'simulated')
            result = ask(QUESTIONS[1],self.db,self.client)
            self.assertEqual(result['status'],'error',output)
            self.assertFalse(result['paragraphs'])
            self.assertFalse(result['sources'])
            self.assertTrue(result['retrieval']['hits'])

    def test_unknown_supported_part_is_explicit_and_no_uncited_facts(self):
        self.client.generate.return_value = ModelReply(json.dumps({'paragraphs':[], 'unknowns':['现有依据没有提供所问细节。']}),{},'simulated')
        result = ask(QUESTIONS[1],self.db,self.client)
        self.assertEqual(result['status'],'insufficient')
        self.assertFalse(result['sources'])

    def test_scope_is_bound_by_backend_even_when_model_summarizes_common_conditions(self):
        self.client.generate.return_value = ModelReply(json.dumps({'paragraphs':[{'text':'模拟：需核对往届生户籍或社保要求。','source_ids':[1,2]}],'unknowns':[]}),{},'simulated')
        result = ask('2027年非应届考生1105报考点',self.db,self.client)
        self.assertEqual(result['status'],'ok')
        contexts = result['paragraphs'][0]['scope_contexts']
        self.assertEqual(contexts,[s['context'] for s in result['sources']])
        self.assertTrue(any('10005' in context and '82401' in context and '82920' in context for context in contexts))
        self.assertTrue(any('黑龙江' in context and '不含' in context for context in contexts))

    def test_model_timeout_error_and_config_failure_keep_checked_evidence(self):
        for code in ['model_timeout','model_unavailable','model_not_configured']:
            self.client.generate.side_effect = ModelError(code)
            result = ask(QUESTIONS[1],self.db,self.client)
            self.assertEqual(result['status'],'error')
            self.assertEqual(result['error_code'],code)
            self.assertFalse(result['paragraphs'])
            self.assertTrue(result['retrieval']['hits'])

    def test_source_disabled_changed_corrupt_or_failed_during_generation_blocks_answer(self):
        for sql in ["UPDATE documents SET enabled=0", "UPDATE documents SET body=body || '变化' WHERE id=2",
                    "UPDATE chunks SET body='损坏' WHERE id=1", "UPDATE retrieval_state SET status='failed'"]:
            # Restore only this isolated database between cases.
            with closing(connect(self.db)) as c, c:
                seed = json.loads((Path(__file__).resolve().parents[1] / 'seed/official_documents.json').read_text(encoding='utf-8'))
                for i, d in enumerate(seed,1):
                    c.execute('UPDATE documents SET body=?,enabled=1 WHERE id=?',(d['body'],i))
            build_index(self.db)
            reply = self.client.generate.return_value
            def mutate(messages):
                self.execute(sql)
                return reply
            self.client.generate.side_effect = mutate
            result = ask(QUESTIONS[1],self.db,self.client)
            self.assertEqual(result['error_code'],'sources_changed',sql)
            self.assertFalse(result['paragraphs'])
            self.assertFalse(result['retrieval']['hits'])

    def test_api_uses_json_and_validates_input(self):
        with TestClient(create_app(self.db, model_client=self.client)) as client:
            result = client.post('/api/ask',json={'query':QUESTIONS[1]})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()['status'],'ok')
            for body in [{'query':' '},{'query':'x'*1001},{'query':'x','extra':'x'}]:
                self.assertEqual(client.post('/api/ask',json=body).status_code,422)


if __name__ == '__main__':
    unittest.main()
