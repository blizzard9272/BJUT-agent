"""Supplementary final-payload credential rejection; never grants data consent."""
import json
import re
from integrations.llm_client import ModelError

FIELDS={'password','passwd','cookie','cookies','set-cookie','authorization','api_key','apikey',
        'access_token','refresh_token','sessionid','token','storage_state','login_state','localstorage','sessionstorage',
        'client_secret','secret','密码','令牌','登录态'}
PATTERN=re.compile(r'(?i)(?:authorization|set-cookie|cookies?)["\x27]?\s*[:：]\s*\S|\bbearer\s+\S|(?:password|passwd|密码|令牌|登录态|api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?id|\btoken|client[_-]?secret|\bsecret|storage[_-]?state|login[_-]?state|localstorage|sessionstorage)["\x27]?\s*[:：=]\s*["\x27]?\S|sk-[A-Za-z0-9_-]{16,}|(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://\S+')

def check(value, *, secret='',depth=0):
    if depth>24:raise ModelError('cloud_material_denied')
    if isinstance(value,dict):
        for key,item in value.items():
            if str(key).lower() in FIELDS and item:raise ModelError('cloud_material_denied')
            check(item,secret=secret,depth=depth+1)
    elif isinstance(value,(list,tuple)):
        for item in value:check(item,secret=secret,depth=depth+1)
    elif isinstance(value,str):
        if PATTERN.search(value) or (secret and len(secret)>12 and secret in value):raise ModelError('cloud_material_denied')
        if value.lstrip().startswith(('{','[')):
            try:parsed=json.loads(value)
            except (ValueError,TypeError):return
            check(parsed,secret=secret,depth=depth+1)
