from agent.grounded_qa import explicit_document_ids

DOCS={1:{'title':'【研究院学术报告】同步辐射光源报告（二十五）从BSRF到HEPS'},
      2:{'title':'【计算机】名师工作坊系列讲座'},
      3:{'title':'同步辐射光源报告'}}

def test_pasted_title_limits_scope_without_book_quotes():
    assert explicit_document_ids(DOCS[1]['title']+' 这个报告讲了什么？',DOCS)==[1]

def test_normalized_title_and_multiple_explicit_sources():
    assert explicit_document_ids('《'+DOCS[1]['title']+'》和《'+DOCS[2]['title']+'》分别讲什么？',DOCS)==[1,2]

def test_model_cannot_select_an_unmentioned_source():
    assert explicit_document_ids('找一些适合参加的活动',DOCS,DOCS[2]['title'])==[]

def test_general_search_preserves_semantic_recall():
    assert explicit_document_ids('有没有物理方面的讲座？',DOCS)==[]
