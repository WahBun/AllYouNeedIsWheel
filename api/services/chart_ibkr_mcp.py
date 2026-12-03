"""Optional IBKR history reader. Runtime never opens a login or registers a client."""
import asyncio
from datetime import datetime
import json
import threading
import time

ROOT = 'https://api.ibkr.com'
RESOURCE = ROOT + '/v1/api/mcp-public'
TOKEN = ROOT + '/oauth2/api/v1/token'
USERINFO = ROOT + '/oauth2/api/v1/userinfo'
SCOPES = frozenset(('openid', 'account-ids', 'mcp.read'))
SCOPE = ' '.join(sorted(SCOPES))
SERVICE = 'Wheel IBKR chart history'
KEY = 'read-only OAuth grant'
_refresh_lock = threading.Lock()


class HistorySetupError(ValueError):
    """Safe, static diagnostics for the operator. Never include broker payloads."""


def check_grant(token):
    if (not isinstance(token, dict) or set(str(token.get('scope', '')).split()) != SCOPES
            or str(token.get('token_type', '')).lower() != 'bearer' or not token.get('access_token')):
        raise HistorySetupError('Unverified read-only history grant')


def sole_live_account(info):
    accounts = info.get('account_ids') if isinstance(info, dict) else None
    if (not isinstance(accounts, list) or len(accounts) != 1 or not isinstance(accounts[0], str)
            or not accounts[0].startswith('U') or not accounts[0][1:].isdigit()):
        raise HistorySetupError('One verified Live account is required')
    return accounts[0]


def keychain():
    # Pin the macOS backend. Do not fall back to plaintext storage.
    from keyring.backends.macOS import Keyring
    return Keyring()


def identify(token):
    import httpx
    check_grant(token)
    with httpx.Client(timeout=6, follow_redirects=False) as client:
        response = client.get(USERINFO, headers={'Authorization':'Bearer '+token['access_token']})
        response.raise_for_status()
        return sole_live_account(response.json())


def runtime_token(account):
    from authlib.integrations.httpx_client import OAuth2Client
    with _refresh_lock:
        vault = keychain()
        saved = vault.get_password(SERVICE, KEY)
        if not saved:
            raise HistorySetupError('Independent IBKR consent is missing')
        grant = json.loads(saved)
        if grant['account'] != account:
            raise HistorySetupError('History grant belongs to another account')
        token = grant['token']
        check_grant(token)
        if token.get('expires_at', 0) <= time.time()+45:
            if not token.get('refresh_token'):
                raise HistorySetupError('IBKR history consent requires renewal')
            with OAuth2Client(grant['client_id'], token_endpoint_auth_method='none', token=token,
                              timeout=8, follow_redirects=False) as client:
                updated = dict(client.refresh_token(TOKEN, refresh_token=token['refresh_token'],
                                                    resource=RESOURCE, scope=SCOPE))
            # A refresh may omit unchanged scope or omit an unrotated refresh token (RFC 6749).
            updated.setdefault('scope',token['scope'])
            updated.setdefault('refresh_token',token['refresh_token'])
            check_grant(updated)
            if identify(updated) != account:
                raise HistorySetupError('Refreshed history identity changed')
            grant['token'] = token = updated
            vault.set_password(SERVICE, KEY, json.dumps(grant))
        return token


def result_object(result):
    if result.isError:
        raise HistorySetupError('IBKR history tool refused the request')
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    if len(result.content) == 1 and result.content[0].type == 'text':
        value = json.loads(result.content[0].text)
        if isinstance(value,dict):
            return value
    raise HistorySetupError('Unrecognized IBKR market data reply')


def history_rows(data):
    if data.get('source') != 'Last' or data.get('chart_step') != 60 or data.get('delayed',0) != 0:
        raise HistorySetupError('Expected real-time entitled one-minute trades')
    cols = [data.get(k) for k in ('time','open','high','low','close')]
    if not all(isinstance(col,list) for col in cols) or not 0 < len(cols[0]) <= 3000 or len({len(c) for c in cols}) != 1:
        raise HistorySetupError('Incomplete IBKR history arrays')
    rows = []
    for stamp,o,h,l,c in zip(*cols):
        dt = datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if dt.utcoffset() is None or dt.microsecond or dt.second:
            raise HistorySetupError('Invalid exchange minute')
        rows.append(dict(t=int(dt.timestamp())*1000,o=o,h=h,l=l,c=c))
    return rows


async def official_history(token, cid, security, venue):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def only_ib(request):
        if request.url.scheme != 'https' or request.url.host != 'api.ibkr.com' or request.url.port not in (None,443) or request.url.path != '/v1/api/mcp-public':
            raise HistorySetupError('Unexpected IBKR transport destination')

    headers = {'Authorization':'Bearer '+token['access_token']}
    async with httpx.AsyncClient(headers=headers, timeout=10, follow_redirects=False,
                                 event_hooks={'request':[only_ib]}) as http:
        async with streamable_http_client(RESOURCE, http_client=http) as (rx,tx,_):
            async with ClientSession(rx,tx) as session:
                await session.initialize()
                # These are the only brokerage tools this adapter can call.
                snapshot = result_object(await session.call_tool('get_price_snapshot', {
                    'contract_id':cid, 'exchange':venue, 'market_data_names':['top_status']}))
                if snapshot.get('top-status',{}).get('status') != 'REALTIME':
                    raise HistorySetupError('No independent real-time market data permission')
                reply = await session.call_tool('get_price_history', {
                    'contract_id':cid, 'exchange':venue, 'security_type':security, 'outside_rth':security=='FUT',
                    'period':'ONE_DAY', 'step':'ONE_MIN'})
                return history_rows(result_object(reply))


class IBKRConnectorHistory:
    def __init__(self):
        self.slots = threading.BoundedSemaphore(3)

    def __call__(self, account, cid, symbol, local, exchange):
        stock = (symbol=='QQQ' and exchange=='SMART')
        future = symbol in ('MES','MNQ') and exchange=='CME' and local and local!=symbol
        if not (stock or future) or type(cid) is not int or cid <= 0 or not self.slots.acquire(blocking=False):
            raise HistorySetupError('Unsupported or busy history request')
        try:
            token = runtime_token(account)
            if identify(token) != account:
                raise HistorySetupError('IBKR history identity mismatch')
            async def read():
                return await asyncio.wait_for(official_history(token,cid,'STK' if stock else 'FUT',exchange),20)
            return asyncio.run(read())
        except Exception:
            # Errors from the OAuth/HTTP libraries can contain sensitive response text.
            raise HistorySetupError('Independent IBKR history unavailable') from None
        finally:
            self.slots.release()
