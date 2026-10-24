"""Finite daily-update policy. Persistent limits never reset on resume."""
import time

REQUEST_LIMIT = 8000
SECONDS_LIMIT = 1800
SEGMENT_LIMIT = 40


def new_job():
    return {'status': 'running', 'started_at': time.time(), 'request_limit': REQUEST_LIMIT,
            'seconds_limit': SECONDS_LIMIT, 'segment_limit': SEGMENT_LIMIT,
            'cancel_requested': False, 'stop_reason': None}


def charge_uncertain_reservation(state):
    """An interrupted transport can have sent requests: charge its full allowance."""
    reservation = state.pop('request_reservation', None)
    if reservation:
        count = int(reservation['limit'])
        for field in ('run', 'totals'):
            stats = state.setdefault(field, {})
            stats['request_count'] = stats.get('request_count', 0) + count
        state['request_count_is_upper_bound'] = True
        state['uncertain_request_allowance'] = state.get('uncertain_request_allowance', 0) + count


def stop_reason(state, now=None):
    job = state['daily_job']
    if job.get('cancel_requested'):
        return 'cancelled'
    if state.get('totals', {}).get('request_count', 0) >= job['request_limit']:
        return 'round_request_limit'
    if (time.time() if now is None else now) - job['started_at'] >= job['seconds_limit']:
        return 'round_time_limit'
    if len(state.get('run_chain', [])) >= job['segment_limit']:
        return 'round_segment_limit'
    return None
