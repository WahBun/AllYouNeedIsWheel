import json
import time
import unittest
from unittest.mock import Mock, patch

from api.services import chart_ibkr_mcp as m
from api.services.chart_rth_backfill import configured_reader
from ops.ibkr_history_consent import callback_code, registered_public_client

REGISTERED_CAPABILITIES = 'mcp.orders.stage mcp.orders.submit mcp.read mcp.write'

try:
    import httpx
    import authlib.integrations.httpx_client
    from mcp import ClientSession
except ImportError:
    ClientSession = None


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.token=dict(access_token='test-access',token_type='Bearer',scope=m.SCOPE,
                        refresh_token='test-refresh',expires_at=time.time()+300)
        self.grant=dict(account='U111',client_id='preview',token=self.token)

    def test_refuse_write_order_paper_or_ambiguous_grants(self):
        for scope in ('','mcp.read',m.SCOPE+' mcp.write',m.SCOPE+' mcp.orders.stage',m.SCOPE+' mcp.orders.submit'):
            with self.assertRaises(ValueError): m.check_grant(dict(self.token,scope=scope))
        self.assertEqual(m.sole_live_account({'account_ids':['U1234']}),'U1234')
        for accounts in ([None],['DU123'],['U1','U2'],'U123',[],['Uabc']):
            with self.assertRaises(ValueError): m.sole_live_account({'account_ids':accounts})

    def test_readonly_auth_callback_binds_state_path_and_issuer(self):
        for url in ('/bad?state=good&code=x','/ibkr-history?state=wrong&code=x','/ibkr-history?state=good&state=no&code=x'):
            self.assertIsNone(callback_code(url,'good'))
        for url in ('/ibkr-history?state=good&iss=https://elsewhere&code=x','/ibkr-history?state=good&error=denied'):
            with self.assertRaises(ValueError):callback_code(url,'good')
        self.assertEqual(callback_code('/ibkr-history?state=good&code=x&iss=https%3A%2F%2Fapi.ibkr.com','good'),'x')

    def test_registration_checks_callback_public_client_and_read_capability(self):
        redirect = 'http://127.0.0.1:12345/ibkr-history'
        valid = dict(client_id='fixture', scope=REGISTERED_CAPABILITIES, redirect_uris=[redirect],
                     token_endpoint_auth_method='none')
        self.assertEqual(registered_public_client(valid, redirect), 'fixture')
        for changes in (dict(scope='mcp.write'), dict(scope=None), dict(redirect_uris=[]),
                        dict(redirect_uris=[redirect,'https://example.invalid']), dict(client_secret='test'),
                        dict(token_endpoint_auth_method='client_secret_post'), dict(client_id='')):
            with self.assertRaises(ValueError): registered_public_client(dict(valid, **changes), redirect)

    def test_optional_only_and_exclusive(self):
        with patch.dict('os.environ',{},clear=True):
            self.assertIsNone(configured_reader())
        with patch.dict('os.environ',{'WHEEL_IBKR_HISTORY_SOURCE':'ibkr-mcp'},clear=True):
            self.assertIsInstance(configured_reader(),m.IBKRConnectorHistory)
        with patch.dict('os.environ',{'WHEEL_IBKR_HISTORY_SOURCE':'ibkr-mcp','WHEEL_IBKR_HISTORY_ORIGIN':'https://localhost'},clear=True):
            self.assertIsNone(configured_reader())

    def test_history_payload_requires_aligned_real_last_bars(self):
        row=dict(source='Last',chart_step=60,time=['2026-12-03T14:30:00Z'],open=[100],high=[103],low=[99],close=[101])
        self.assertEqual(m.history_rows(row)[0]['t'],1796308200000)
        for bad in (dict(source='Midpoint'),dict(delayed=900),dict(chart_step=300),dict(time=['2026-12-03T14:30:00']),dict(close=[])):
            with self.assertRaises(ValueError):m.history_rows(dict(row,**bad))

    @unittest.skipUnless(ClientSession,'optional IBKR preview packages are not installed')
    def test_expired_access_refreshes_without_browser_and_refuses_wider_grants(self):
        from authlib.integrations.httpx_client import OAuth2Client
        vault=Mock(); self.token['expires_at']=0
        vault.get_password.return_value=json.dumps(self.grant)
        fresh=dict(self.token,access_token='new',expires_at=time.time()+500)
        with patch.object(m,'keychain',return_value=vault), patch.object(m,'identify',return_value='U111'), \
             patch.object(OAuth2Client,'refresh_token',return_value=fresh) as refresh:
            self.assertEqual(m.runtime_token('U111')['access_token'],'new')
            self.assertEqual(refresh.call_args.args[0],m.TOKEN)
            self.assertEqual(refresh.call_args.kwargs['scope'],m.SCOPE)
            self.assertEqual(json.loads(vault.set_password.call_args.args[-1])['token'],fresh)
            for update in (dict(fresh,scope=m.SCOPE+' mcp.write'), {k:v for k,v in fresh.items() if k!='scope'}):
                refresh.return_value=update;vault.set_password.reset_mock()
                with self.assertRaises(ValueError):m.runtime_token('U111')
                vault.set_password.assert_not_called()
            refresh.reset_mock()
            with self.assertRaises(ValueError):m.runtime_token('U222')
            refresh.assert_not_called()

    def test_no_price_read_when_identity_changes(self):
        reader=m.IBKRConnectorHistory()
        with patch.object(m,'runtime_token',return_value=self.token),patch.object(m,'identify',return_value='U222'), \
             patch.object(m,'official_history') as history:
            with self.assertRaises(ValueError):reader('U111',7,'MES','MESZ6','CME')
            history.assert_not_called()


@unittest.skipUnless(ClientSession,'optional IBKR preview packages are not installed')
class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_only_calls_entitlement_then_exact_cme_trade_history(self):
        client_type=httpx.AsyncClient
        for status in ('REALTIME','DELAYED'):
            tools=[]
            def handle(req):
                self.assertEqual(str(req.url),m.RESOURCE)
                self.assertEqual(req.headers['authorization'],'Bearer fixture')
                msg=json.loads(req.content); method=msg['method']
                if method=='notifications/initialized':return httpx.Response(202)
                if method=='initialize':
                    result=dict(protocolVersion=msg['params']['protocolVersion'],capabilities={'tools':{}},serverInfo={'name':'fixture','version':'1'})
                elif method=='tools/list':
                    result={'tools':[{'name':name,'inputSchema':{'type':'object'}} for name in ('get_price_snapshot','get_price_history')]}
                elif method=='tools/call':
                    name=msg['params']['name'];args=msg['params']['arguments'];tools.append(name)
                    self.assertEqual(args['contract_id'],11);self.assertEqual(args['exchange'],'CME')
                    if name=='get_price_snapshot':
                        self.assertEqual(args['market_data_names'],['top_status'])
                        data={'top-status':{'status':status}}
                    elif name=='get_price_history':
                        self.assertEqual(args,dict(contract_id=11,exchange='CME',security_type='FUT',outside_rth=True,step='ONE_MIN',period='ONE_DAY'))
                        data=dict(chart_step=60,source='Last',time=['2026-12-03T14:30:00Z'],open=[10],high=[12],low=[9],close=[11])
                    else:self.fail(name)
                    result={'content':[{'type':'text','text':json.dumps(data)}]}
                else:self.fail(method)
                return httpx.Response(200,json={'jsonrpc':'2.0','id':msg['id'],'result':result})
            def create(**kwargs):
                return client_type(transport=httpx.MockTransport(handle),**kwargs)
            with patch.object(httpx,'AsyncClient',side_effect=create):
                if status=='REALTIME':
                    rows=await m.official_history({'access_token':'fixture'},11,'FUT','CME')
                    self.assertEqual(rows[0]['c'],11)
                    self.assertEqual(tools,['get_price_snapshot','get_price_history'])
                else:
                    with self.assertRaises((ValueError,ExceptionGroup)):
                        await m.official_history({'access_token':'fixture'},11,'FUT','CME')
                    self.assertEqual(tools,['get_price_snapshot'])


@unittest.skipUnless(ClientSession,'optional IBKR preview packages are not installed')
class ConsentTests(unittest.TestCase):
    def test_real_pkce_client_uses_only_read_and_matches_callback_before_storing(self):
        from base64 import urlsafe_b64encode
        from hashlib import sha256
        from urllib.parse import parse_qs,urlsplit
        from http.client import HTTPConnection
        from threading import Thread
        from ops import ibkr_history_consent as flow

        wire={}; vault=Mock()
        def mock_ib(req):
            if str(req.url)==m.ROOT+'/oauth2/register':
                body=json.loads(req.content);self.assertEqual(body['scope'],m.SCOPE)
                self.assertEqual(body['token_endpoint_auth_method'],'none')
                return httpx.Response(201,json=dict(body,client_id='fixture-client',scope=REGISTERED_CAPABILITIES))
            self.assertEqual(str(req.url),m.TOKEN)
            data=parse_qs(req.content.decode());self.assertEqual(data['resource'],[m.RESOURCE])
            self.assertEqual(data['code'],['mock-code']);self.assertIn('code_verifier',data)
            challenge=urlsafe_b64encode(sha256(data['code_verifier'][0].encode()).digest()).decode().rstrip('=')
            self.assertEqual(wire['challenge'],challenge)
            token=dict(access_token='test-access',refresh_token='test-refresh',token_type='Bearer',expires_in=300)
            if wire['issued'] is not None: token['scope']=wire['issued']
            return httpx.Response(200,json=token)
        def enter(url):
            dest=urlsplit(url);self.assertEqual(dest.netloc,'api.ibkr.com')
            query=parse_qs(dest.query);self.assertEqual(query['scope'],[m.SCOPE])
            self.assertEqual(query['code_challenge_method'],['S256']);self.assertEqual(query['resource'],[m.RESOURCE])
            wire['challenge']=query['code_challenge'][0]
            local=urlsplit(query['redirect_uri'][0]);self.assertEqual(local.hostname,'127.0.0.1')
            def submit():
                c=HTTPConnection(local.hostname,local.port,timeout=6)
                try:
                    c.request('GET',local.path+'?code=mock-code&state='+query['state'][0]);c.getresponse().read()
                finally:c.close()
            thread=Thread(target=submit);thread.start();self.addCleanup(thread.join,6)
            return True
        with patch.object(flow,'discovery',return_value=dict(registration_endpoint=m.ROOT+'/oauth2/register',authorization_endpoint=m.ROOT+'/oauth2/authorize')), \
             patch.object(httpx.HTTPTransport,'handle_request',lambda self,req:mock_ib(req)), \
             patch.object(flow.webbrowser,'open',side_effect=enter), \
             patch.object(flow,'identify',return_value='U111') as identify,patch.object(flow,'keychain',return_value=vault):
            with patch('builtins.print'):
                for scope in (None,'mcp.read',m.SCOPE+' mcp.write',m.SCOPE+' mcp.orders.submit'):
                    wire['issued']=scope
                    with self.assertRaises(ValueError): flow.authorize()
                    identify.assert_not_called()
                    vault.set_password.assert_not_called()
                wire['issued']=m.SCOPE
                flow.authorize()
        stored=json.loads(vault.set_password.call_args.args[-1])
        self.assertEqual(stored['account'],'U111')
        self.assertEqual(stored['token']['scope'],m.SCOPE)
