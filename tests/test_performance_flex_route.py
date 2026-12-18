import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from api.services.performance_service import download, fetch_flex


class FlexRouteTests(unittest.TestCase):
    def test_only_explicit_boolean_changes_route_for_both_flex_calls(self):
        response = '<FlexStatementResponse><Status>Success</Status><ReferenceCode>ref</ReferenceCode></FlexStatementResponse>'
        for value in (None, False, 'true', True):
            with self.subTest(value=value), patch('api.services.performance_service.time.sleep'), patch('api.services.performance_service.download', side_effect=[response,'report']) as request:
                self.assertEqual(fetch_flex(dict(token='dummy', query_id='q', flex_direct_https=value)), 'report')
                paths = [urlsplit(c.args[0]).path.rsplit('/',1)[1] for c in request.call_args_list]
                self.assertEqual(paths, ['SendRequest', 'GetStatement'])
                self.assertEqual([c.kwargs for c in request.call_args_list], [({'direct_https': True} if value is True else {})] * 2)

    def test_direct_disables_proxy_and_does_not_enable_redirects(self):
        target = 'api.services.performance_service.urllib.request.'
        with patch(target + 'ProxyHandler') as proxy, patch(target + 'build_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'report'
            self.assertEqual(download('https://example.invalid', direct_https=True), 'report')
            proxy.assert_called_once_with({})
            self.assertEqual(opener.call_args.args[1].__name__, 'NoRedirect')
            proxy.reset_mock()
            self.assertEqual(download('https://example.invalid'), 'report')
            proxy.assert_not_called()
