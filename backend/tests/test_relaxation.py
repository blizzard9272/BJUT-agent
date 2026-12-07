"""Stage-6 controlled relaxation: evidence-shape guards may relax, identity guards may not."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ingestion.ingestion import DocumentInput, import_documents
from retrieval import search as search_module
from retrieval.search import build_index, init_search_schema, search, validate_evidence


def make_db(docs):
    temp = TemporaryDirectory()
    db = Path(temp.name) / 'relax.sqlite3'
    import_documents([DocumentInput.model_validate(d) for d in docs], db)
    init_search_schema(db)
    build_index(db)
    return temp, db


class RelaxationTest(unittest.TestCase):
    def setUp(self):
        self.temp, self.db = make_db([{
            'title': '2026年硕士研究生招生公告',
            'body': '网上报名：2026年10月15日至24日，报名系统每天9:00至22:00开放。',
            'url': 'https://www.bjut.edu.cn/synthetic-relax-window',
        }])
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self._reset)

    def _reset(self):
        search_module.RELAX_ON_EMPTY = False
        search_module.RELAX_ATTRIBUTE = False

    def test_empty_result_relaxes_only_evidence_shape_guards(self):
        query = '2026年报名什么时候开始'
        strict = search(query, self.db)
        self.assertEqual(strict['hits'], [])
        self.assertFalse(strict['relaxation']['applied'])
        search_module.RELAX_ON_EMPTY = True
        relaxed = search(query, self.db)
        self.assertTrue(relaxed['hits'])
        self.assertTrue(relaxed['relaxation']['applied'])
        self.assertEqual(relaxed['relaxation']['reasons'], ['enrollment_time_window'])
        hit = relaxed['hits'][0]
        self.assertEqual(hit['relaxed_filter'], 'enrollment_time_window')
        self.assertIn('受控规则放宽', relaxed['message'])
        # Traceability survives relaxation: the excerpt is still a verbatim slice.
        self.assertIn(hit['excerpt'], '网上报名：2026年10月15日至24日，报名系统每天9:00至22:00开放。')
        self.assertRegex(hit['locator'], r'正文第\d+段')
        validate_evidence(relaxed, self.db)

    def test_identity_guard_is_never_relaxed(self):
        temp, db = make_db([{
            'title': '报考点现场确认安排',
            'body': '报考点现场确认须携带学生证，按学院安排分时办理。',
            'url': 'https://www.bjut.edu.cn/synthetic-relax-anchor',
        }])
        self.addCleanup(temp.cleanup)
        search_module.RELAX_ON_EMPTY = True
        result = search('1105报考点现场确认需要带什么', db)
        self.assertEqual(result['hits'], [])
        self.assertFalse(result['relaxation']['applied'])

    def test_attribute_mode_needs_an_attribute_question(self):
        temp, db = make_db([{
            'title': '2026年硕士研究生招生章程',
            'body': '考生应在规定时间登录研招网填写报考信息并缴纳报考费。',
            'url': 'https://www.bjut.edu.cn/synthetic-relax-attribute',
        }])
        self.addCleanup(temp.cleanup)
        search_module.RELAX_ATTRIBUTE = True
        plain = search('非全日制报考条件有哪些', db)
        self.assertEqual(plain['hits'], [])
        self.assertFalse(plain['relaxation']['applied'])
        attribute = search('非全日制报考条件咨询电话是多少', db)
        self.assertTrue(attribute['hits'])
        self.assertEqual(attribute['relaxation']['reasons'], ['part_time'])


if __name__ == '__main__':
    unittest.main()
