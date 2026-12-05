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


if __name__ == '__main__':
    unittest.main()
