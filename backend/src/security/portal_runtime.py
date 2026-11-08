"""Portal collection permission is independent from cloud processing consent."""
from contextvars import ContextVar

bridge_request = ContextVar('portal_bridge_request', default=None)

def configuration(runtime, *, cloud_mode):
    value=runtime.get('portal_access')
    if value is None:
        return {'enabled':not cloud_mode,'manage_process':not cloud_mode,'automatic_sync':not cloud_mode}
    if (not isinstance(value,dict) or set(value)!={'enabled','manage_process','automatic_sync'}
            or any(type(v) is not bool for v in value.values())
            or (not value['enabled'] and (value['manage_process'] or value['automatic_sync']))):
        raise ValueError('portal_runtime_invalid')
    return dict(value)
