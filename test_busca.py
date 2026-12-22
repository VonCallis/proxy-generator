from pathlib import Path
import sqlite3
import tempfile
import unittest
import json
import io
import time
from unittest.mock import patch

from estado_proxy import SourceState
import sites_proxy as sites


class FakeHeaders:
    def __init__(self, charset=None):
        self.charset = charset

    def get_content_charset(self):
        return self.charset


class FakeResponse:
    def __init__(self, body, charset=None):
        self.body = body
        self.headers = FakeHeaders(charset)

    def read(self, limit=-1):
        return self.body if limit is None or limit < 0 else self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SearchTests(unittest.TestCase):
    def test_global_feeds_accept_multiple_countries(self):
        rows = [{'ip': '8.8.8.8', 'port': 1080, 'protocol': 'socks4', 'country': 'US'},
                {'ip': '9.9.9.9', 'port': 1080, 'protocol': 'socks4', 'country': 'BR'}]
        self.assertEqual(sites.parse_geo_json(rows, 'socks4', country=None), ['8.8.8.8:1080', '9.9.9.9:1080'])
        self.assertEqual(sites.parse_geo_json(rows, 'socks4'), ['9.9.9.9:1080'])

    def test_global_sources_are_optional_and_deduplicated(self):
        definitions = (('BR', 'https://example.com/br', 'text'),)
        global_definitions = (('Global', 'https://example.com/all', 'text'),)
        with patch.object(sites, 'WEBSITES', definitions), patch.object(sites, 'GLOBAL_WEBSITES', global_definitions), patch.object(sites, 'fetch_site', return_value=['8.8.8.8:1080']) as fetching:
            self.assertEqual(sites.collect_sites('socks4', countries='todos'), ['8.8.8.8:1080'])
            self.assertEqual(fetching.call_count, 2)
            fetching.reset_mock()
            sites.collect_sites('socks4', countries='br')
            self.assertEqual(fetching.call_count, 1)

    def test_connect_403_preserves_status_and_remains_permanent(self):
        import gerador_proxy as app
        from validacao_proxy import RequestFailure
        class FakeSocket:
            def __init__(self):
                self.buffer = io.BytesIO(b'HTTP/1.1 403 Forbidden\r\n\r\n')
            def settimeout(self, value):
                pass
            def sendall(self, value):
                pass
            def recv(self, count):
                return self.buffer.read(count)
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(), 'http', 'example.com', None, time.monotonic()+1)
        self.assertEqual(raised.exception.reason, 'http_403')
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            state.record('http', '8.8.8.8:80', None, reason=raised.exception.reason, approved=False)
            with patch('estado_proxy.time.time', return_value=99999999999):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 6), [])

    def test_unavailable_shared_document_is_requested_only_once(self):
        with patch.object(sites, 'WEBSITES', (('site', 'https://example.com/brazil', 'lister'),)), patch.object(sites, 'read_site', side_effect=TimeoutError()) as reading:
            self.assertEqual(sites.collect_sites('socks4', expand=True), [])
        self.assertEqual(reading.call_count, 1)

    def test_legacy_failures_can_recover_but_approvals_remain_blocked(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legacy.sqlite3'
            connection = sqlite3.connect(path)
            connection.execute('CREATE TABLE attempts (protocol TEXT, endpoint TEXT, tested_at REAL, latency REAL, PRIMARY KEY(protocol, endpoint))')
            connection.executemany('INSERT INTO attempts VALUES (?,?,?,?)', [('socks4', '8.8.8.8:1080', 1000, None), ('socks4', '9.9.9.9:1080', 1000, 100)])
            connection.commit()
            connection.close()
            with SourceState(path) as state, patch('estado_proxy.time.time', return_value=1000+7*3600):
                self.assertEqual(state.unseen('socks4', ['8.8.8.8:1080', '9.9.9.9:1080'], 6), ['8.8.8.8:1080'])
                self.assertEqual(state.db.execute('SELECT count(*) FROM attempts').fetchone()[0], 2)

    def test_cooldown_grows_after_repeated_transient_failures(self):
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            with patch('estado_proxy.time.time', return_value=1000):
                state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
            with patch('estado_proxy.time.time', return_value=1000+7*3600):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 6), ['8.8.8.8:80'])
                state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
            with patch('estado_proxy.time.time', return_value=1000+14*3600):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 6), [])
            with patch('estado_proxy.time.time', return_value=1000+20*3600):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 6), ['8.8.8.8:80'])

    def test_approved_is_not_reintroduced_after_a_later_failure(self):
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            state.record('http', '8.8.8.8:80', 100, approved=True)
            state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
            with patch('estado_proxy.time.time', return_value=99999999999):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 1), [])
                self.assertEqual(state.unseen('socks4', ['8.8.8.8:80'], 1), [])

    def test_fresh_endpoints_are_prioritized_over_retries(self):
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            with patch('estado_proxy.time.time', return_value=1000):
                state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
            with patch('estado_proxy.time.time', return_value=1000+7*3600):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80', '9.9.9.9:80'], 6), ['9.9.9.9:80', '8.8.8.8:80'])

    def test_security_failures_do_not_get_transient_retries(self):
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            state.record('http', '8.8.8.8:80', None, reason='certificado_invalido', approved=False)
            with patch('estado_proxy.time.time', return_value=99999999999):
                self.assertEqual(state.unseen('http', ['8.8.8.8:80'], 6), [])

    def test_prior_export_history_stays_protected_across_protocols(self):
        with tempfile.TemporaryDirectory() as folder, SourceState(Path(folder) / 'state.sqlite3') as state:
            state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
            state.protect_approved('http', ['8.8.8.8:80'])
            with patch('estado_proxy.time.time', return_value=99999999999):
                self.assertEqual(state.unseen('socks4', ['8.8.8.8:80'], 1), [])

    def test_expanded_search_keeps_native_protocol_first_and_fetches_html_once(self):
        body = '<tr><td>8.8.8.8:80</td><td>HTTP</td><td>Brazil</td></tr><tr><td>9.9.9.9:1080</td><td>SOCKS4</td><td>Brazil</td></tr>'
        with patch.object(sites, 'WEBSITES', (('site', 'https://example.com/brazil', 'lister'),)), patch.object(sites, 'read_site', return_value=body) as reading:
            candidates = sites.collect_sites('socks4', expand=True)
        self.assertEqual(candidates, ['9.9.9.9:1080', '8.8.8.8:80'])
        self.assertEqual(reading.call_count, 1)

    def test_proxy_lister_downloads_linked_country_pages(self):
        first = '<tr><td>8.8.8.8:1080</td><td>SOCKS4</td><td>Brazil</td></tr><a href="/free-proxies/country/brazil?page=2#proxy-results">2</a>'
        second = '<tr><td>9.9.9.9:1080</td><td>SOCKS4</td><td>Brazil</td></tr>'
        with patch.object(sites, 'read_site', side_effect=[first, second]) as reading:
            values = sites.fetch_site('https://proxylister.com/free-proxies/country/brazil', 'lister', 'socks4')
        self.assertEqual(values, ['8.8.8.8:1080', '9.9.9.9:1080'])
        self.assertIn('page=2', reading.call_args.args[0])

    def test_geolocated_json_never_leaks_other_countries(self):
        payload = [{'protocol': 'socks4', 'host': '8.8.8.8', 'port': 1080, 'geolocation': {'country': {'iso_code': 'BR'}}}, {'protocol': 'socks4', 'host': '9.9.9.9', 'port': 1080, 'geolocation': {'country': {'iso_code': 'US'}}}]
        self.assertEqual(sites.parse_geo_json(payload, 'socks4'), ['8.8.8.8:1080'])

    def test_empty_queue_explanation_is_written_without_any_proxy_tests(self):
        from relatorio_proxy import ReportBundle
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'results.txt'
            with ReportBundle(path, {'protocol': 'socks4'}) as report:
                report.update_pool({'collected': 10, 'eligible': 0, 'filter': {'em_espera': 10}})
                value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
                self.assertEqual(value['context']['last_pool']['filter']['em_espera'], 10)


    def test_text_feeds_accept_metadata_schemes_and_comments(self):
        body = ('1.2.3.4:8080:US\n'
                '5.6.7.8:1080 # lista antiga\n'
                'socks5://9.9.9.9:1080\n'
                'http://8.8.4.4:80\n'
                '10.0.0.1:3128\n'
                '127.0.0.1:80\n'
                '# comentário\n'
                'inválida\n')
        self.assertEqual(sites.parse_text(body, 'http'), ['1.2.3.4:8080', '5.6.7.8:1080', '8.8.4.4:80'])
        # Linhas sem protocolo declarado servem a qualquer protocolo; o validador real decide.
        self.assertEqual(sites.parse_text(body, 'socks5'), ['1.2.3.4:8080', '5.6.7.8:1080', '9.9.9.9:1080'])
        self.assertEqual(sites.parse_text(body, 'socks4'), ['1.2.3.4:8080', '5.6.7.8:1080'])
        self.assertEqual(sites.parse_text('1.2.3.4:8080:US', 'http', loose=False), [])

    def test_table_parser_reads_schemes_credentials_and_attributes(self):
        body = (
            '<tr><td><button aria-label="copiar">https:// 129.151.38.112:443</button></td><td>HTTPS</td><td>Elite</td><td>Brazil</td></tr>'
            '<tr><td>8.8.8.8</td><td>1080</td><td><span data-protocol="socks5"></span></td></tr>'
            '<tr data-country="United States"><td>9.9.9.9</td><td>80</td><td>HTTP</td></tr>'
            '<tr><td>user:pass@1.2.3.4</td><td>3128</td><td>HTTP</td></tr>'
        )
        self.assertEqual(sites.parse_table(body, 'http'), ['129.151.38.112:443', 'user:pass@1.2.3.4:3128'])
        self.assertEqual(sites.parse_table(body, 'socks5'), ['8.8.8.8:1080'])

    def test_table_parser_never_accepts_private_or_reserved_addresses(self):
        body = (
            '<tr><td>10.0.0.1:8080</td><td>HTTP</td><td>Brazil</td></tr>'
            '<tr><td>127.0.0.1:80</td><td>HTTP</td><td>Brazil</td></tr>'
            '<tr><td>8.8.8.8:0</td><td>HTTP</td><td>Brazil</td></tr>'
            '<tr><td>8.8.4.4:70000</td><td>HTTP</td><td>Brazil</td></tr>'
            '<tr><td>8.8.8.8:8080</td><td>HTTP</td><td>Brazil</td></tr>'
        )
        self.assertEqual(sites.parse_table(body, 'http'), ['8.8.8.8:8080'])

    def test_protocol_matching_normalizes_published_aliases(self):
        self.assertTrue(sites.matches_protocol('HTTPS', 'http'))
        self.assertTrue(sites.matches_protocol('SOCKS5H', 'socks5'))
        self.assertTrue(sites.matches_protocol('socks4a elite', 'socks4'))
        self.assertFalse(sites.matches_protocol('HTTPS', 'socks5'))
        self.assertFalse(sites.matches_protocol('socks5', 'http'))

    def test_json_adapters_reject_unexpected_shapes_without_crashing(self):
        with self.assertRaisesRegex(ValueError, 'inválida'):
            sites.parse_proxy5([], 'http')
        with self.assertRaisesRegex(ValueError, 'inválida'):
            sites.parse_proxy5({'results': 'texto'}, 'http')
        self.assertEqual(sites.parse_proxy5({'results': [
            {'ip_address': '8.8.8.8', 'port': 80, 'protocols': ['HTTP'], 'country_code': None},
            {'ip_address': '8.8.8.8', 'port': 80, 'protocols': [1, 2], 'country_code': 'BR'},
            {'ip_address': '8.8.8.8', 'port': True, 'protocols': ['HTTP'], 'country_code': 'BR'},
            {'ip_address': '8.8.8.8', 'port': 'oitenta', 'protocols': ['HTTP'], 'country_code': 'BR'},
        ]}, 'http'), [])
        self.assertEqual(sites.parse_proxy5({'results': [
            {'ip_address': '8.8.8.8', 'port': '8080', 'protocols': ['HTTP'], 'country': 'Brazil'},
        ]}, 'http'), ['8.8.8.8:8080'])
        with self.assertRaisesRegex(ValueError, 'inválida'):
            sites.parse_country_json(42, 'http')
        self.assertEqual(sites.parse_country_json(
            [{'ip': '8.8.8.8', 'port': 80, 'protocol': 'HTTP', 'country': 'Brazil'}], 'http',
        ), ['8.8.8.8:80'])
        with self.assertRaisesRegex(ValueError, 'geolocalização'):
            sites.parse_geo_json({'nada': []}, 'http')
        self.assertEqual(sites.parse_geo_json({'proxies': [
            {'ip': '8.8.8.8', 'port': 80, 'protocols': ['https'], 'country': 'br'},
            {'ip': '9.9.9.9', 'port': 80, 'protocols': ['http'], 'country': 'US'},
        ]}, 'http'), ['8.8.8.8:80'])

    def test_nova_decoder_supports_repeat_without_executing_remote_code(self):
        self.assertEqual(sites.decode_nova_script('document.write("190.93".repeat(1).substring(0).concat("1.".split("").reverse().join("")).concat("2182.121".substring(4-2, 10-4)).concat([53,55].map((code) => String.fromCharCode(code-5)).join("")))'), '190.93.182.102')
        self.assertEqual(sites.decode_nova_script('document.write("206.84.38.164".repeat(2).substring(13))'), '206.84.38.164')
        self.assertEqual(sites.decode_nova_script('document.write("8.8".concat(alert(1)))'), '')
        self.assertEqual(sites.decode_nova_script('document.write(open("http://exemplo"))'), '')
        self.assertEqual(sites.decode_nova_script('document.write("8.8.8.8".substring(0, 3).repeat(99))'), '')
        self.assertEqual(sites.decode_nova_script(None), '')
        body = '<tr><td><script>document.write("190.93".repeat(1).substring(0).concat("1.".split("").reverse().join("")).concat("2182.121".substring(4-2, 10-4)).concat([53,55].map((code) => String.fromCharCode(code-5)).join("")))</script></td><td>3128</td><td></td><td></td><td></td><td>Brazil</td></tr>'
        self.assertEqual(sites.parse_nova(body, 'http'), ['190.93.182.102:3128'])

    def test_nova_accepts_plain_rows_and_ignores_other_countries(self):
        body = ('<tr><td>8.8.8.8</td><td>8080</td><td></td><td></td><td></td><td>Brazil</td></tr>'
                '<tr><td>9.9.9.9</td><td>80</td><td></td><td></td><td></td><td>France</td></tr>')
        self.assertEqual(sites.parse_nova(body, 'http'), ['8.8.8.8:8080'])

    def test_challenge_page_is_reported_instead_of_parsed(self):
        body = b'<html><head><title>Just a moment...</title></head><body>Enable JavaScript and cookies to continue</body></html>'
        with patch.object(sites.urllib.request, 'urlopen', return_value=FakeResponse(body, 'utf-8')):
            with self.assertRaisesRegex(ValueError, 'desafio'):
                sites.read_site('https://exemplo.com/lista')

    def test_read_site_decodes_declared_charset_and_limits_size(self):
        with patch.object(sites.urllib.request, 'urlopen', return_value=FakeResponse('Brasília'.encode('latin-1'), 'ISO-8859-1')):
            self.assertEqual(sites.read_site('https://exemplo.com/lista'), 'Brasília')
        with patch.object(sites, 'MAX_SITE_BYTES', 16):
            with patch.object(sites.urllib.request, 'urlopen', return_value=FakeResponse(b'x' * 40)):
                with self.assertRaisesRegex(ValueError, '24 MB'):
                    sites.read_site('https://exemplo.com/lista')

    def test_curl_fallback_is_argument_list_and_only_for_blocked_requests(self):
        import subprocess
        import urllib.error
        blocked = urllib.error.HTTPError('https://exemplo.com/lista', 403, 'Forbidden', {}, None)
        finished = subprocess.CompletedProcess(['curl'], 0, b'8.8.8.8:8080\n', b'')
        url = 'https://exemplo.com/lista?pais=BR;rm -rf /'
        with patch.object(sites.urllib.request, 'urlopen', side_effect=blocked), \
                patch.object(sites.shutil, 'which', return_value='curl'), \
                patch.object(sites.subprocess, 'run', return_value=finished) as running:
            self.assertEqual(sites.read_site(url), '8.8.8.8:8080\n')
        command = running.call_args.args[0]
        self.assertIsInstance(command, list)
        self.assertEqual(command.count(url), 1)
        self.assertNotIn('shell', running.call_args.kwargs)
        unavailable = urllib.error.HTTPError('https://exemplo.com/lista', 503, 'indisponível', {}, None)
        with patch.object(sites.urllib.request, 'urlopen', side_effect=unavailable), \
                patch.object(sites.shutil, 'which', return_value='curl'), \
                patch.object(sites.subprocess, 'run') as running:
            with self.assertRaises(urllib.error.HTTPError):
                sites.read_site('https://exemplo.com/lista')
        self.assertEqual(running.call_count, 0)

    def test_unavailable_pages_and_adapters_do_not_abort_the_collection(self):
        definitions = (
            ('quebrada', 'https://exemplo.com/quebrada', 'spys'),
            ('ok', 'https://exemplo.com/ok', 'text'),
        )
        def fetch(url, adapter, protocol):
            if 'quebrada' in url:
                raise AttributeError("'list' object has no attribute 'get'")
            return ['8.8.8.8:80']
        with patch.object(sites, 'WEBSITES', definitions), patch.object(sites, 'fetch_site', side_effect=fetch):
            self.assertEqual(sites.collect_sites('http'), ['8.8.8.8:80'])
        with patch.object(sites, 'read_site', return_value='8.8.8.8:80') as reading:
            with self.assertRaisesRegex(ValueError, 'adaptador'):
                sites.fetch_site('https://exemplo.com/x', 'desconhecido', 'http')
        self.assertEqual(reading.call_count, 0)

    def test_lister_downloads_only_linked_pages(self):
        first = ('<tr><td>8.8.8.8:1080</td><td>SOCKS4</td><td>Brazil</td></tr>'
                 '<a href="/free-proxies/country/brazil?page=2">2</a>'
                 '<a href="/free-proxies/country/brazil?page=3">3</a>'
                 '<a href="/free-proxies/country/brazil?page=99">99</a>'
                 '<a href="/outra/pagina?page=4">4</a>')
        second = '<tr><td>9.9.9.9:1080</td><td>SOCKS4</td><td>Brazil</td></tr>'
        third = '<tr><td>7.7.7.7:1080</td><td>SOCKS4</td><td>Brazil</td></tr>'
        with patch.object(sites, 'read_site', side_effect=[first, second, third]) as reading:
            values = sites.fetch_site('https://proxylister.com/free-proxies/country/brazil', 'lister', 'socks4')
        self.assertEqual(values, ['8.8.8.8:1080', '9.9.9.9:1080', '7.7.7.7:1080'])
        pages = [call.args[0] for call in reading.call_args_list[1:]]
        self.assertEqual(len(pages), 2)
        self.assertTrue(all('page=2' in url or 'page=3' in url for url in pages))

    def test_plain_and_script_extraction_survive_broken_markup(self):
        self.assertEqual(sites.plain('<td>8.8.8.8<script>document.write(1)</script>)</td>'), '8.8.8.8 )')
        self.assertEqual(sites.plain('8.8.8.8<script>sem fechamento'), '8.8.8.8')
        self.assertEqual(sites.plain('<' * 20000)[:4], '<' * 4)
        self.assertEqual(sites.plain(None), '')
        self.assertEqual(sites.script_bodies('<script>a=1;</script><script src="x.js"></script><script>b=2;'), ['a=1;', 'b=2;'])
        self.assertEqual(sites.plain('&lt;b&gt;8.8.8.8&lt;/b&gt;'), '<b>8.8.8.8</b>')

    def test_site_groups_are_exposed_and_global_sources_are_optional(self):
        self.assertEqual(sites.WEBSITE_GROUPS['br'], sites.WEBSITES)
        self.assertEqual(sites.WEBSITE_GROUPS['todos'], sites.WEBSITES + sites.GLOBAL_WEBSITES)
        adapters = {adapter for _, _, adapter in sites.WEBSITES + sites.GLOBAL_WEBSITES}
        self.assertTrue({'spys', 'world', 'proxy5', 'text', 'lister', 'scrappey', 'privasto', 'rola', 'country_json', 'databay', 'nova', 'geo_json'} <= adapters)
        with patch.object(sites, 'WEBSITES', ()), patch.object(sites, 'GLOBAL_WEBSITES', ()):
            self.assertEqual(sites.collect_sites('http', countries='todos'), [])
            self.assertEqual(sites.collect_sites('http'), [])


if __name__ == '__main__':
    unittest.main()
