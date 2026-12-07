"""Loopback-only authenticated bridge to the isolated visible Edge collector."""
from __future__ import annotations

import json
import os
from pathlib import Path
import httpx
from integrations.llm_client import ModelError


class PortalError(RuntimeError):
    def __init__(self, code: str, stage: str | None = None):
        self.code = code if code in {
            'collector_unavailable', 'portal_unavailable', 'portal_disabled', 'login_required',
            'portal_access_not_confirmed', 'unverified_destination_blocked',
            'external_destination_blocked', 'destination_scope_denied', 'destination_address_unsafe',
            'destination_dns_changed', 'destination_unverified', 'destination_connect_failed',
            'proxy_authentication_failed', 'proxy_connection_failed', 'proxy_tunnel_failed',
            'tls_certificate_invalid', 'dns_resolution_failed', 'navigation_timeout', 'navigation_failed',
            'notice_structure_unrecognized', 'pagination_control_missing',
            'request_limit', 'collector_busy', 'collector_not_owned',
            'collector_port_unavailable', 'collector_dependency_missing', 'collector_start_failed',
            'collector_start_timeout', 'browser_launch_failed', 'browser_executable_missing',
            'browser_permission_denied', 'browser_closed', 'browser_process_closed', 'browser_profile_in_use',
            'browser_process_start_failed', 'browser_launch_error_unclassified', 'browser_disconnected',
            'portal_structure_unrecognized', 'portal_http_rejected', 'portal_url_invalid',
            'portal_url_unverified_host', 'cancelled',
            'entry_locator_stale_or_ambiguous', 'entry_target_not_found',
            'notice_detail_identity_unconfirmed', 'notice_detail_ambiguous',
            'notice_detail_unrecognized', 'detail_scan_limited', 'detail_title_mismatch',
            'asset_redirect_limit', 'asset_length_unknown', 'asset_size_limit', 'asset_download_is_html',
            'asset_download_not_image',
        } else 'portal_unavailable'
        self.stage = stage if stage in {
            'identity', 'current_binding', 'page_binding', 'navigation_ready', 'category_candidates',
            'category_candidate', 'more_candidate', 'more_click', 'list_wait', 'list_parse'
        } else None
        super().__init__(self.code)


class PortalClient:
    def __init__(self, private_dir: Path, *, api_port: int = 18106):
        self.private_dir = Path(private_dir).resolve()
        self.base = f'http://127.0.0.1:{api_port}'
        self.token_file = self.private_dir / 'collector.token'

    def call(self, action: str, payload: dict | None = None, *, timeout: float = 900) -> dict:
        import re
        from security.portal_runtime import bridge_request, configuration
        runtime_file = os.environ.get('BJUT_RUNTIME_FILE')
        if runtime_file:
            runtime = json.loads(Path(runtime_file).read_text('utf-8'))
            if not configuration(runtime, cloud_mode=runtime.get('generation_mode') == 'cloud')['enabled']:
                raise PortalError('portal_disabled')
        if not isinstance(action,str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,79}',action):
            raise PortalError('destination_scope_denied')
        grant=bridge_request.set(self.base+'/v1/'+action)
        try:
            token = self.token_file.read_text('ascii').strip()
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client:
                response = client.post(self.base + '/v1/' + action, json=payload or {},
                                       headers={'X-P33-Token': token})
            value = response.json()
            if not isinstance(value, dict):
                raise PortalError('collector_unavailable')
            if value.get('error'):
                raise PortalError(str(value['error']), value.get('stage'))
            if response.status_code != 200:
                raise PortalError('collector_unavailable')
            return value
        except PortalError:
            raise
        except ModelError:
            raise PortalError('destination_scope_denied') from None
        except (OSError, ValueError, TypeError, httpx.HTTPError):
            raise PortalError('collector_unavailable') from None
        finally:
            bridge_request.reset(grant)

