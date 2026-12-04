"""Explicit Pro-only consent and source checks. The chart never runs this program."""
import argparse
import hmac
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import parse_qs, urlsplit
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.services.chart_ibkr_mcp import (
    ROOT, RESOURCE, TOKEN, USERINFO, SCOPES, SCOPE, KEY, SERVICE,
    HistorySetupError, IBKRConnectorHistory, check_grant, identify, keychain,
)


def discovery():
    import httpx
    with httpx.Client(timeout=8, follow_redirects=False) as http:
        def get(url):
            res = http.get(url)
            res.raise_for_status()
            return res.json()
        resource = get(RESOURCE+'/.well-known/oauth-protected-resource')
        issuer = get(ROOT+'/.well-known/oauth-authorization-server')
    expected = {'issuer':ROOT, 'authorization_endpoint':ROOT+'/oauth2/authorize',
                'registration_endpoint':ROOT+'/oauth2/register','token_endpoint':TOKEN,'userinfo_endpoint':USERINFO}
    if (resource.get('resource') != RESOURCE or resource.get('authorization_servers') != [ROOT]
            or 'mcp.read' not in resource.get('scopes_supported',[])
            or not SCOPES.issubset(issuer.get('scopes_supported',[]))
            or any(issuer.get(k)!=v for k,v in expected.items())
            or 'S256' not in issuer.get('code_challenge_methods_supported',[])
            or 'refresh_token' not in issuer.get('grant_types_supported',[])
            or 'none' not in issuer.get('token_endpoint_auth_methods_supported',[])):
        raise HistorySetupError('Official authorization metadata did not match')
    return issuer


def callback_code(path, expected_state):
    parsed = urlsplit(path)
    query = parse_qs(parsed.query)
    if parsed.path != '/ibkr-history' or len(query.get('state',[])) != 1 or not hmac.compare_digest(query['state'][0],expected_state):
        return None
    if query.get('iss',[ROOT]) != [ROOT] or 'error' in query or len(query.get('code',[])) != 1:
        raise HistorySetupError('Consent was declined or could not be verified')
    return query['code'][0]


def registered_public_client(reply, redirect):
    # RFC 7591 client metadata describes capabilities, not a user's token.
    # IB's public registration lists MCP capabilities, including optional writes.
    # Never copy this list to the authorization URL or into an issued grant.
    if not isinstance(reply, dict) or not isinstance(reply.get('client_id'), str) or not reply['client_id'].strip():
        raise HistorySetupError('IBKR did not register the preview client')
    if reply.get('redirect_uris') != [redirect]:
        raise HistorySetupError('IBKR did not register this local callback')
    if reply.get('token_endpoint_auth_method') != 'none' or reply.get('client_secret'):
        raise HistorySetupError('IBKR did not register a public PKCE client')
    registered_scope = reply.get('scope')
    if not isinstance(registered_scope, str) or 'mcp.read' not in registered_scope.split():
        raise HistorySetupError('IBKR registration does not include market data read access')
    return reply['client_id']


def authorize():
    import httpx
    from authlib.integrations.httpx_client import OAuth2Client
    issuer = discovery()
    state = secrets.token_urlsafe(36)
    code = None
    finished = False
    class Handler(BaseHTTPRequestHandler):
        timeout = 5
        def do_GET(self):
            nonlocal code,finished
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                self.send_error(400); return
            try:
                code = callback_code(self.path,state)
            except ValueError:
                finished = True
                self.send_error(400,'Authorization did not complete')
                return
            if code is None:
                self.send_error(404); return
            finished = True
            self.send_response(200)
            self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','no-referrer')
            self.end_headers()
            self.wfile.write(b'Returned to Wheel. You can close this tab.')
        def log_message(self,*args):
            pass
    with HTTPServer(('127.0.0.1',0),Handler) as server:
        server.timeout = 1
        redirect = f'http://127.0.0.1:{server.server_port}/ibkr-history'
        metadata = dict(client_name='Wheel chart history (read only)',redirect_uris=[redirect],scope=SCOPE,
                        grant_types=['authorization_code','refresh_token'],response_types=['code'],
                        token_endpoint_auth_method='none')
        with httpx.Client(timeout=8,follow_redirects=False) as http:
            registered = http.post(issuer['registration_endpoint'],json=metadata)
            registered.raise_for_status()
            client = registered.json()
        client_id = registered_public_client(client, redirect)
        with OAuth2Client(client_id,redirect_uri=redirect,scope=SCOPE,code_challenge_method='S256',
                          token_endpoint_auth_method='none',timeout=10,follow_redirects=False) as auth:
            verifier = secrets.token_urlsafe(64)
            url,_ = auth.create_authorization_url(issuer['authorization_endpoint'],state=state,
                                                  code_verifier=verifier,resource=RESOURCE)
            if not webbrowser.open(url):
                raise HistorySetupError('Could not open the official IBKR consent page')
            deadline = time.monotonic()+300
            while not finished and time.monotonic() < deadline:
                server.handle_request()
            if not code:
                raise HistorySetupError('Consent did not complete')
            token = dict(auth.fetch_token(TOKEN,code=code,grant_type='authorization_code',
                                          code_verifier=verifier,redirect_uri=redirect,resource=RESOURCE))
    # The registered client can request more rights. Require the issuer to
    # explicitly confirm the exact granted scopes before even fetching identity.
    check_grant(token)
    if not token.get('refresh_token') or not token.get('expires_at'):
        raise HistorySetupError('IBKR did not grant renewable read-only access')
    account = identify(token)
    keychain().set_password(SERVICE,KEY,json.dumps(dict(account=account,client_id=client_id,token=token)))
    print('Renewable read-only consent saved to the macOS login Keychain.')


def check(symbols):
    from datetime import datetime
    from api.services.chart_sessions import NY, session_windows
    from api.services.chart_rth_backfill import closed_minutes
    if len(symbols)!=3 or {s.split('=')[0] for s in symbols} != {'QQQ','MES','MNQ'}:
        raise HistorySetupError('Supply QQQ, MES and MNQ qualified contract IDs')
    grant = keychain().get_password(SERVICE,KEY)
    if not grant:
        raise HistorySetupError('No independent read-only consent')
    account = json.loads(grant)['account']
    reader = IBKRConnectorHistory()
    from re import fullmatch
    for arg in symbols:
        sym,_,v=arg.partition('=')
        parts=v.split(',')
        if (sym=='QQQ' and len(parts)!=1) or (sym!='QQQ' and (
                len(parts)!=2 or not fullmatch(sym+r'[HMUZ][0-9]{1,2}',parts[1]))):
            raise HistorySetupError('Use a qualified contract and exact future expiry')
        local = sym if sym=='QQQ' else parts[1]
        now=time.time()
        day=datetime.fromtimestamp(now,NY).date().isoformat()
        windows=session_windows(day,day,sym!='QQQ')
        if not windows or now < windows[0][0]+60:
            raise HistorySetupError('No completed regular-session minutes for today')
        start,end=windows[0]
        cutoff=min(int(now)//60*60,end)
        raw = reader(account,int(parts[0]),sym,local,'SMART' if sym=='QQQ' else 'CME')
        rows=closed_minutes(raw,start,cutoff)
        missing=sum(t not in rows for t in range(start,cutoff,60))
        print(f'{local}: {len(rows)} closed minutes, {missing} missing.')
        if missing:
            raise HistorySetupError('Independent history is incomplete')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    cmd=parser.add_subparsers(dest='action',required=True)
    cmd.add_parser('discovery',help='Read public broker metadata only')
    cmd.add_parser('authorize',help='Register a read-only client and open the official IBKR consent page')
    cmd.add_parser('check',help='Read actual current-session bars with existing consent; never opens a login').add_argument('symbols',nargs=3)
    args=parser.parse_args()
    try:
        if args.action=='discovery':
            discovery()
            print('Official IBKR endpoint supports read-only consent, PKCE and token refresh. No account was accessed.')
        elif args.action=='authorize':
            authorize()
        else:
            check(args.symbols)
    except HistorySetupError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        # Never echo URLs, codes, tokens, account identifiers or broker error payloads.
        print(f'IBKR history {args.action} did not complete ({type(error).__name__}).',file=sys.stderr)
        sys.exit(1)
