"""Legacy digests do not block unchanged notices; actual changes remain blocked."""
from pathlib import Path
import sys
from copy import deepcopy
import pytest
HOME=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HOME/'app'),str(HOME.parents[2]/'backend')]
from asset_service import notice_content_matches


def example():
    parent={'title':'合成通知','body':'报名时间为十月一日。','url':'https://www.bjut.edu.cn/synthetic'}
    stored=dict(parent,normalized_url=parent['url'],department='合成部门',category='校发通知',content_fingerprint='legacy-digest')
    captured=dict(parent,department='合成部门',category='校发通知')
    return parent,stored,captured


def test_unchanged_legacy_notice_can_bind_attachments_without_any_body_update():
    parent,stored,captured=example()
    before=deepcopy((parent,stored,captured))
    assert notice_content_matches(parent,stored,captured)
    assert (parent,stored,captured)==before


@pytest.mark.parametrize('field',['title','body','url','department','category'])
def test_current_portal_content_changes_still_reject(field):
    parent,stored,captured=example()
    captured[field]+='changed'
    assert not notice_content_matches(parent,stored,captured)


@pytest.mark.parametrize('field',['title','body','url'])
def test_stored_notice_must_also_match_current_document(field):
    parent,stored,captured=example()
    parent[field]+='changed'
    assert not notice_content_matches(parent,stored,captured)
