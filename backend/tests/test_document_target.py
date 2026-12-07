"""Target-document constraints are question-scoped; missing metadata is unknown."""
import unittest

from agent import document_target
from agent import web_retrieval_graph
from agent.cloud_intent import RetrievalTask


class DocumentTargetTests(unittest.TestCase):
    def test_notice_ordinal_and_year(self):
        target = document_target.constraints(
            "2027年审核通知（四）中，网上报名截止时间和统计截止时间分别是什么？")
        self.assertEqual(target["years"], [2027])
        self.assertEqual(target["doc_type"], "通知")
        self.assertEqual(target["ordinal"], ("通知", 4))

    def test_degree_attached_to_document_not_applicant_class(self):
        target = document_target.constraints(
            "北京工业大学2026年硕士研究生招生章程中，MBA、MPA、教育管理方向"
            "本科毕业、高职专科毕业以及已获硕士、博士学位的人员分别要求几年工作经验？")
        self.assertEqual(target["doc_type"], "招生章程")
        self.assertEqual(target["degree"], "硕士")

    def test_wrong_notice_ordinal_is_a_contradiction(self):
        target = document_target.constraints("2027年审核通知（四）的统计截止时间")
        status, reasons = document_target.candidate_status(
            "北京工业大学2027年硕士研究生报考点网上报名审核通知（三）",
            "https://yanzhao.bjut.edu.cn/info/1025/18210.htm", target)
        self.assertEqual(status, "mismatch")
        self.assertIn("document_version_mismatch:3", reasons)

    def test_matching_notice_is_selected(self):
        target = document_target.constraints("2027年审核通知（四）的统计截止时间")
        status, reasons = document_target.candidate_status(
            "北京工业大学2027年硕士研究生报考点网上报名审核通知（四）",
            "https://yanzhao.bjut.edu.cn/info/1025/18217.htm", target)
        self.assertEqual((status, reasons), ("match", []))

    def test_doctoral_charter_is_not_the_master_charter(self):
        target = document_target.constraints("2026年硕士研究生招生章程")
        status, reasons = document_target.candidate_status(
            "北京工业大学2026年工程类专业学位博士研究生招生章程",
            "https://yanzhao.bjut.edu.cn/info/1709/17906.htm", target)
        self.assertEqual(status, "mismatch")
        self.assertIn("degree_mismatch:博士", reasons)

    def test_related_notice_is_not_a_charter(self):
        target = document_target.constraints("2026年硕士研究生招生章程")
        status, reasons = document_target.candidate_status(
            "关于2027年选调应届优秀大学毕业生工作的通知",
            "https://my.bjut.edu.cn/page/site/commonInfo/noticeDetail/112406", target)
        self.assertEqual(status, "mismatch")
        self.assertIn("document_type_mismatch:通知", reasons)

    def test_missing_ordinal_is_unknown_not_mismatch(self):
        target = document_target.constraints("2027年审核通知（四）的统计截止时间")
        status, reasons = document_target.candidate_status(
            "北京工业大学2027年硕士研究生报考点网上报名审核通知",
            "https://yanzhao.bjut.edu.cn/info/1025/1.htm", target)
        self.assertEqual(status, "unknown")
        self.assertIn("document_version_unknown", reasons)

    def test_no_explicit_object_is_not_filtered(self):
        target = document_target.constraints("北京工业大学创建于哪一年？")
        status, reasons = document_target.candidate_status(
            "北京工业大学2026年公开招聘公告", "https://www.bjut.edu.cn/info/1072/9464.htm", target)
        self.assertEqual((status, reasons), ("match", []))

    def test_public_query_keeps_explicit_notice_ordinal(self):
        task = RetrievalTask(
            task_id="a" * 24,
            query="2027年审核通知（四）中，网上报名截止时间和统计截止时间分别是什么？",
            items=["网上报名截止时间", "统计截止时间"], branch="web", round_no=1)
        query = web_retrieval_graph._public_query(task)
        self.assertIn("2027年", query)
        self.assertIn("通知(4)", query)

    def test_ranking_prefers_matching_notice_over_wrong_one(self):
        task = RetrievalTask(
            task_id="a" * 24,
            query="2027年审核通知（四）中，网上报名截止时间和统计截止时间分别是什么？",
            items=["网上报名截止时间", "统计截止时间"], branch="web", round_no=1)
        candidates = [
            {"title": "北京工业大学2027年硕士研究生报考点网上报名审核通知（三）",
             "url": "https://yanzhao.bjut.edu.cn/info/1025/18210.htm", "snippet": ""},
            {"title": "北京工业大学2027年硕士研究生报考点网上报名审核通知（四）",
             "url": "https://yanzhao.bjut.edu.cn/info/1025/18217.htm", "snippet": ""},
        ]
        ranked = web_retrieval_graph._rank_candidates(candidates, task)
        self.assertIn("（四）", ranked[0]["title"])


    def test_focused_terms_are_object_shaped_not_full_question(self):
        terms = document_target.focused_terms(
            "根据2027年硕士研究生审核通知（四），网上报名截止时间和统计截止时间分别是什么？")
        text = " ".join(terms)
        self.assertIn("北京工业大学", text)
        self.assertIn("2027年", text)
        self.assertIn("硕士", text)
        self.assertIn("通知四", text)
        self.assertIn("通知（四）", text)
        self.assertNotIn("统计截止时间分别是什么", text)


if __name__ == "__main__":
    unittest.main()
