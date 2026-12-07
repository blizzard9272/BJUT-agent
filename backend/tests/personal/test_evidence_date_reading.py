"""Reading must reach dated evidence before the final answer contract checks it."""
from agent.evidence_reader import _evidence_spans


def test_reads_date_before_subject_in_a_different_chunk_from_anchor():
    first = '11月6日、13日，研究生干部集中培训顺利开展，全体成员参加。'
    second = '培训围绕工作纪律和沟通方法开展讲解。'
    body = first + '\n\n' + second
    rows = [{'id': 1, 'locator': '正文第1段', 'body': first},
            {'id': 2, 'locator': '正文第2段', 'body': second}]
    spans = _evidence_spans(body, [(0, len(first), rows[0]),
                                  (len(first) + 2, len(body), rows[1])],
                            rows[1], ['培训开展的具体日期'], 1200)
    assert any(body[start:end] == first for start, end, _, _ in spans)


def test_unrelated_or_unannounced_date_is_not_added_as_support():
    first = '通知于11月6日发布。培训开展日期另行通知。'
    second = '培训将介绍沟通方法。'
    body = first + '\n\n' + second
    rows = [{'id': 1, 'locator': '正文第1段'}, {'id': 2, 'locator': '正文第2段'}]
    spans = _evidence_spans(body, [(0, len(first), rows[0]),
                                  (len(first) + 2, len(body), rows[1])],
                            rows[1], ['培训开展的具体日期'], 1200)
    assert not any(start == 0 for start, _, _, _ in spans)
