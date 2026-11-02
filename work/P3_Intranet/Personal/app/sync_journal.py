"""Local durable gaps and normal-material watermarks, independent of body coverage."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from portal_categories import PORTAL_CATEGORIES

TRANSIENT = {'navigation_timeout', 'destination_connect_failed', 'proxy_connection_failed',
             'proxy_tunnel_failed', 'dns_resolution_failed', 'notice_detail_unrecognized',
             'read_failed', 'navigation_failed'}
RESTRICTIONS = {'destination_unverified', 'destination_scope_denied',
                'destination_address_unsafe', 'external_destination_blocked'}


def restriction_confirmed(evidence, title_hash):
    # Browser ERR_BLOCKED_BY_CLIENT alone is deliberately insufficient.
    return bool(evidence and evidence.get('entry_title_sha256') == title_hash
                and evidence.get('decision') == 'deny'
                and evidence.get('reason') in RESTRICTIONS
                and len(evidence.get('policy_sha256', '')) == 64
                and len(evidence.get('destination_sha256', '')) == 64)


class SyncJournal:
    def __init__(self, home, writer, namespace=None):
        folder = Path(home) / 'private'
        if namespace:
            if namespace != 'backfill': raise ValueError('sync_namespace_invalid')
            folder = folder / namespace
        self.path = folder / 'time-sync-journal.json'
        self.archive = self.path.with_name('baseline-time-sync-progress.json')
        self.writer = writer

    def read(self):
        if not self.path.exists():
            return {'version': 1, 'baseline': None, 'successful_watermark': None,
                    'gaps': {}, 'receipts': {}}
        value = json.loads(self.path.read_text('utf-8'))
        if value.get('version') != 1:
            raise ValueError('sync_journal_invalid')
        return value

    def save(self, value):
        self.writer(self.path, value)

    @staticmethod
    def enumerated(state):
        return bool(state and set(state.get('categories',{}))==set(PORTAL_CATEGORIES) and all(
            row.get('complete') or row.get('enumeration_complete')
            for row in state['categories'].values()))

    def import_baseline(self, state):
        value = self.read()
        if not self.enumerated(state) or state.get('pending_receipt'):
            return value
        if state.get('campaign_kind') != 'initial':
            return value
        if any(not re.fullmatch('[a-f0-9]{64}',cursor.get('entry_title_sha256',''))
               for row in state['categories'].values() for cursor in row.get('failed_reads') or []):
            raise ValueError('sync_gap_identity_unavailable')
        if value['baseline'] and all(sha256((category+'\n'+cursor['entry_title_sha256']).encode()).hexdigest()
            in value['gaps'] for category,row in state['categories'].items() for cursor in row.get('failed_reads') or []):
            return value
        # Archive before replacing the live checkpoint with an incremental sweep.
        if not self.archive.exists() and not value['baseline']:
            self.writer(self.archive, deepcopy(state))
        value['baseline'] = value['baseline'] or {'date_from': state['date_from'], 'date_to': state['date_to'],
                             'range_enumerated': True, 'run_id': state['run_id']}
        value['successful_watermark'] = value['successful_watermark'] or state['date_to']
        self.save(value)
        for category, row in state['categories'].items():
            for cursor in row.get('failed_reads') or []:
                title_hash=cursor.get('entry_title_sha256','')
                key=sha256((category+'\n'+title_hash).encode()).hexdigest()
                if key not in self.read()['gaps']:
                    if not self.record_gap(category, cursor, row.get('reason') or 'read_failed', legacy=True):
                        raise ValueError('sync_gap_identity_unavailable')
        return self.read()

    def record_gap(self, category, cursor, reason, *, legacy=False, event_id=None):
        title_hash = cursor.get('entry_title_sha256')
        if not isinstance(title_hash, str) or not re.fullmatch('[a-f0-9]{64}',title_hash):
            return False  # Never detach an unidentifiable failure.
        value = self.read()
        key = sha256((category + '\n' + title_hash).encode()).hexdigest()
        old = value['gaps'].get(key) or {}
        evidence = cursor.get('restriction_evidence') or {}
        attempts = int(old.get('automatic_attempts', 0)) + (0 if legacy or (event_id and old.get('last_event')==event_id) else 1)
        confirmed = restriction_confirmed(evidence, title_hash)
        state = ('restricted' if confirmed else 'unconfirmed_block' if reason == 'unverified_destination_blocked'
                 else 'retry_pending' if reason in TRANSIENT and attempts < 2 else 'review_required')
        value['gaps'][key] = {**old, 'gap_id': key, 'category': category,
            'entry_title_sha256': title_hash, 'cursor': cursor, 'reason': reason, 'state': state,
            'original_reason': old.get('original_reason') or old.get('reason') or reason,
            'restriction_confirmed': confirmed, 'automatic_attempts': attempts,
            'last_event':event_id,
            'automatic_retry': state == 'retry_pending', 'permanently_ignored': False,
            'updated_at': datetime.now(timezone.utc).isoformat()}
        self.save(value)
        return True

    def resolve(self, category, title_hash):
        if not title_hash:
            return
        value = self.read()
        key = sha256((category + '\n' + title_hash).encode()).hexdigest()
        if key in value['gaps'] and value['gaps'][key]['state'] != 'resolved':
            value['gaps'][key].update(state='resolved', automatic_retry=False,
                resolved_at=datetime.now(timezone.utc).isoformat())
            self.save(value)

    def is_pending(self, category, title_hash):
        if not title_hash:return False
        key=sha256((category+'\n'+title_hash).encode()).hexdigest()
        return self.read()['gaps'].get(key,{}).get('state','resolved')!='resolved'

    def skipped(self, category):
        return [row['entry_title_sha256'] for row in self.read()['gaps'].values()
                if row['category'] == category and row['state'] != 'resolved'
                and not row['automatic_retry']]

    def public(self):
        value = self.read()
        gaps = [{key: row.get(key) for key in ('gap_id', 'category', 'reason', 'state',
            'restriction_confirmed', 'automatic_attempts', 'automatic_retry', 'permanently_ignored')}
            for row in value['gaps'].values() if row['state'] != 'resolved']
        return {'baseline': value['baseline'], 'range_enumerated': bool(value['baseline']),
                'incremental_ready': bool(value['baseline']),
                'body_coverage_complete': bool(value['baseline']) and not gaps,
                'successful_watermark': value['successful_watermark'],
                'gap_count': len(gaps), 'gaps': gaps}

    def finish(self, state, summary):
        value = self.read()
        value['successful_watermark'] = max(value.get('successful_watermark') or state['date_to'], state['date_to'])
        value['last_success_at'] = datetime.now(timezone.utc).isoformat()
        value['receipts'].setdefault(state['run_id'], {**deepcopy(summary),
            'successful_watermark':value['successful_watermark']})
        self.save(value)

    def receipt(self, run_id):
        return self.read()['receipts'].get(run_id)

    def request_retry(self, gap_id):
        value=self.read()
        row=value['gaps'].get(gap_id)
        if not row or row['state']=='resolved':
            raise ValueError('sync_gap_unavailable')
        if row['restriction_confirmed']:
            raise ValueError('sync_gap_restricted')
        row.update(state='retry_pending',automatic_retry=True,automatic_attempts=1)
        self.save(value)
        return {'gap_id':gap_id,'queued':True,'maximum_attempts':1,'permission_changed':False}
