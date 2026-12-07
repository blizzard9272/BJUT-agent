"""Synthetic paragraph structure: headings, clauses, short fragments, long cuts.

These cases use invented text only; they pin the chunking contract that the
retrieval index and the citation locator rely on.
"""
import unittest

from retrieval.search import MAX_CHUNK_CHARS, paragraphs


def chunk(body, **options):
    return list(paragraphs(body, **options))


class ChunkingTest(unittest.TestCase):
    def test_chapter_and_clause_labels_reach_the_locator(self):
        body = ('第一章 总则\n\n第一条 为规范合成流程，制定本办法。\n\n'
                '第二条 合成申请由学院受理并核对材料。\n\n第二章 附则\n\n'
                '第三条 本办法自发布之日起施行。')
        items = chunk(body)
        self.assertEqual([item[0] for item in items],
                         ['第一条 为规范合成流程，制定本办法。',
                          '第二条 合成申请由学院受理并核对材料。',
                          '第三条 本办法自发布之日起施行。'])
        self.assertIn('第一章', items[0][1])
        self.assertIn('第一条', items[0][1])
        self.assertIn('第二章', items[2][1])
        self.assertIn('第三条', items[2][1])

    def test_short_fragment_joins_the_next_paragraph(self):
        body = '特此通知。\n\n请各学院于2026年5月1日前提交合成材料。'
        items = chunk(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], body)
        self.assertIn('至第2段', items[0][1])

    def test_short_fragment_does_not_swallow_an_attachment_line(self):
        body = ('下附材料。\n\n附件：合成表格 (https://www.bjut.edu.cn/a.pdf)\n\n'
                '正文继续说明合成流程与核对方式。')
        items = chunk(body)
        self.assertEqual([item[0] for item in items],
                         ['下附材料。', '正文继续说明合成流程与核对方式。'])
        self.assertTrue(all('附件：' not in item[0] for item in items))

    def test_long_paragraph_is_cut_on_sentences_with_lead_in_context(self):
        sentence = '合成第{n}项要求申请人在规定时间内提交完整材料并核对个人信息。'
        body = ''.join(sentence.format(n=n) for n in range(1, 81))
        self.assertGreater(len(body), MAX_CHUNK_CHARS * 2)
        items = chunk(body)
        self.assertGreater(len(items), 2)
        self.assertTrue(all(len(item[0]) <= MAX_CHUNK_CHARS for item in items))
        self.assertTrue(all(item[0] in body for item in items))
        self.assertIn('（第1部分）', items[0][1])
        self.assertFalse((items[0][2] or '').startswith('上文：'))
        self.assertIn('（第2部分）', items[1][1])
        self.assertTrue(items[1][2].startswith('上文：'))

    def test_merged_chunk_keeps_the_original_whitespace(self):
        body = '短句一。\n\n\n\n第二段合成正文内容较长，足以独立成为一个片段。'
        items = chunk(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], body.strip())
        self.assertIn(items[0][0], body)

    def test_parent_heading_becomes_context_for_later_clauses(self):
        parent = '（一）合成条件说明与材料清单'
        body = parent + '\n\n第一项合成要求满足学籍条件并按时提交材料。\n\n第二项合成要求完成现场核验。'
        items = chunk(body)
        self.assertEqual(items[1][2], parent)
        self.assertIn('所属上文第1段', items[1][1])
        self.assertEqual(items[2][2], parent)

    def test_section_heading_alone_produces_no_chunk(self):
        self.assertEqual(chunk('一、合成报名条件'), [])
        self.assertEqual(chunk('二、合成材料'), [])

    def test_mixed_document_keeps_spans_ordered_and_bounded(self):
        body = '\n\n'.join([
            '北京工业大学合成资料管理办法',
            '第一章 总则',
            '第一条 为规范合成资料的整理与核验，制定本办法。',
            '短句。',
            '第二条 合成资料按段落切分，长段按句切分，短段并入下一段。',
            '附件：合成申请表 (https://www.bjut.edu.cn/apply.pdf)',
            '[原文图片：未解析，请查看官方原文]',
            '第二章 申请与核验',
            ('第三条 申请人应在规定时间内提交材料，并核对课程、时间、地点与联系方式；'
             '学院应在收到材料后完成初审，研究生院负责复核并公布结果；') * 12,
            '第四章 附则',
            '第四条 本办法自发布之日起施行。',
        ])
        items = chunk(body)
        self.assertGreaterEqual(len(items), 5)
        unique = [item[1] for item in items]
        self.assertEqual(len(unique), len(set(unique)))
        for text, locator, context, terms in items:
            self.assertIn(text, body)
            self.assertLessEqual(len(text), MAX_CHUNK_CHARS)
            self.assertTrue(terms)
            self.assertNotIn('原文图片', text)
            self.assertNotIn('附件：', text)
        joined = '\n'.join(text for text, *_ in items)
        self.assertLess(body.index(items[0][0]), body.index(items[-1][0]))
        self.assertIn('第三条', joined)
        self.assertEqual(chunk(body), items)

    def test_attachment_widget_is_dropped_but_prose_reference_stays(self):
        body = ('读者借阅册数及天数规定见附件《图书借阅权限表》。\n\n'
                '- 附件【 [合成申请表.docx](https://www.bjut.edu.cn/system/download.jsp)\n\n'
                '正文继续说明合成资料的核对方式与办理地点。')
        items = chunk(body)
        joined = '\n'.join(item[0] for item in items)
        self.assertNotIn('附件【', joined)
        self.assertNotIn('download.jsp', joined)
        self.assertIn('见附件《图书借阅权限表》', joined)
        self.assertIn('正文继续说明合成资料的核对方式与办理地点。', joined)

    def test_table_header_and_list_lead_in_become_traceable_context(self):
        header = '读者类型 | 借书册数 | 借阅天数'
        body = '\n\n'.join([
            '第八条 借阅权限如下：',
            '合成借阅权限表',
            header,
            '教工 | 20 | 61',
            '其他人员 | 3 | 31',
            '以下情况不能续借，请读者注意：',
            '1.各类工具书。',
            '2.各类光盘。',
        ])
        items = chunk(body)
        rows = {item[0]: item for item in items}
        staff = rows['教工 | 20 | 61']
        self.assertIn(f'；表头第3段', staff[1])
        self.assertIn(f'表头：{header}', staff[2])
        other = rows['其他人员 | 3 | 31']
        self.assertEqual(other[2], staff[2])
        self.assertIn('表头：', other[2])
        tool = next(item for item in items if item[0].startswith('1.各类工具书。'))
        self.assertIn('；清单头第6段', tool[1])
        self.assertEqual(tool[2], '清单头：以下情况不能续借，请读者注意：')
        # Structure links must stay verbatim and never enter the chunk body.
        for text, locator, context, terms in items:
            self.assertIn(text, body)
            self.assertNotIn('表头：', text)
            self.assertNotIn('清单头：', text)

    def test_circled_clauses_stay_with_their_condition_introduction(self):
        body = ('2.往届考生，指非应届本科毕业生，且符合下列条件之一：\n\n'
                '①户籍所在地为北京市。\n\n②在北京市工作且连续缴纳合成保险六个月。')
        items = chunk(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][0], body)
        self.assertIn('至第3段', items[0][1])


if __name__ == '__main__':
    unittest.main()
