import tempfile
import json
from pathlib import Path
import unittest
import sys
import subprocess
from unittest.mock import patch

from estado_proxy import SourceState
import sites_proxy as sites


class RefreshTests(unittest.TestCase):
    def test_checkbox_column_does_not_hide_valid_proxy_address(self):
        body = '<tr><td><input type="checkbox"></td><td>8.8.8.8</td><td>8080</td><td>HTTP</td><td>Brazil</td></tr><tr><td></td><td>9.9.9.9</td><td>80</td><td>HTTP</td><td>France</td></tr>'
        self.assertEqual(sites.parse_table(body, 'http', country_column=4, address_column=1), ['8.8.8.8:8080'])

    def test_country_json_filters_other_countries_and_wrong_protocols(self):
        payload = {'proxies': [{'ip': '8.8.8.8', 'port': 8080, 'protocol': 'HTTPS', 'country_code': 'BR'}, {'ip': '9.9.9.9', 'port': 1080, 'protocol': 'SOCKS5', 'country_code': 'BR'}, {'ip': '1.1.1.1', 'port': 80, 'protocol': 'HTTP', 'country_code': 'US'}]}
        self.assertEqual(sites.parse_country_json(payload, 'http'), ['8.8.8.8:8080'])
        self.assertEqual(sites.parse_country_json(payload, 'socks5'), ['9.9.9.9:1080'])

    def test_proxynova_uses_only_numeric_string_operations(self):
        body = '<tr><td><script>document.write("8.99".substring(0+0,3-1).concat("8.777".substring(0,2)).concat("8.66".substring(0,2)).concat("8ZZ".substring(0,1)))</script></td><td>8080</td><td></td><td></td><td></td><td>Brazil</td></tr>'
        self.assertEqual(sites.parse_nova(body, 'http'), ['8.8.8.8:8080'])
        self.assertEqual(sites.parse_nova(body, 'socks5'), [])

    def test_proxynova_decodes_known_text_transforms_and_rejects_unknown_code(self):
        self.assertEqual(sites.decode_nova_script('document.write(atob("OC44Lg==").concat("8.8"))'), '8.8.8.8')
        self.assertEqual(sites.decode_nova_script('document.write("8.8.8.8".split("").reverse().join(""))'), '8.8.8.8')
        self.assertEqual(sites.decode_nova_script('document.write([55,45,55,45,55,45,55].map((code) => String.fromCharCode(code+1)).join(""))'), '8.8.8.8')
        self.assertEqual(sites.decode_nova_script('document.write(atob("OC44LjguOA==").concat(window.location))'), '')

    def test_databay_adapter_rejects_a_login_or_different_country_page(self):
        body = '<h1>Create account</h1><tr><td>8.8.8.8:8080</td><td>HTTP</td><td>Elite</td></tr>'
        with patch.object(sites, 'read_site', return_value=body):
            with self.assertRaises(ValueError):
                sites.fetch_site('https://databay.com/free-proxy-list/brazil', 'databay', 'http')
        public = '<h1>Free Brazil Proxy List</h1><tr><td>8.8.8.8:8080</td><td>HTTP</td><td>Elite</td></tr>'
        with patch.object(sites, 'read_site', return_value=public):
            self.assertEqual(sites.fetch_site('https://databay.com/free-proxy-list/brazil', 'databay', 'http'), ['8.8.8.8:8080'])

    def test_country_pages_support_combined_address_and_reject_other_countries(self):
        body = '<tr><td>8.8.8.8<span>:</span>8080</td><td><img alt="Brazil flag"></td><td>HTTP</td></tr><tr><td>9.9.9.9:80</td><td>United States</td><td>HTTP</td></tr>'
        self.assertEqual(sites.parse_table(body, 'http', country_column=1), ['8.8.8.8:8080'])

    def test_hidden_global_rows_are_not_imported_from_brazil_page(self):
        body = '<tr data-cc="US" class="hidden"><td>9.9.9.9</td><td>80</td><td>US</td><td>http</td></tr><tr data-cc="BR"><td>8.8.8.8</td><td>1080</td><td>Brazil</td><td>socks5</td></tr>'
        self.assertEqual(sites.parse_table(body, 'http', country_column=2), [])
        self.assertEqual(sites.parse_table(body, 'socks5', country_column=2), ['8.8.8.8:1080'])

    def test_protocol_downloads_keep_only_valid_public_endpoints(self):
        with patch.object(sites, 'read_site', return_value='8.8.8.8:1080\n127.0.0.1:80\ninvalid\n9.9.9.9:70000') as read:
            result = sites.fetch_site('https://proxyspace.pro/country/br/{protocol}.txt', 'text', 'socks5')
        self.assertEqual(result, ['8.8.8.8:1080'])
        self.assertEqual(read.call_args.args[0], 'https://proxyspace.pro/country/br/socks5.txt')

    def test_one_source_timeout_does_not_abort_other_sources(self):
        def fetch(url, adapter, protocol):
            if 'broken' in url:
                raise subprocess.TimeoutExpired('curl', 30)
            return ['8.8.8.8:80']
        definitions = (('broken', 'https://broken.example', 'text'), ('working', 'https://working.example', 'text'))
        with patch.object(sites, 'WEBSITES', definitions), patch.object(sites, 'fetch_site', side_effect=fetch):
            self.assertEqual(sites.collect_sites('http'), ['8.8.8.8:80'])

    def test_each_command_refreshes_even_when_snapshot_is_still_fresh(self):
        import gerador_proxy as app
        downloads = []
        def collect(protocol, cache, force, **kwargs):
            def download():
                downloads.append(True)
                return [f'8.8.8.{len(downloads)}:80']
            return cache.cached('test-site', download, force=force)
        def approve(candidates, protocol, max_ms, goal, workers, saved, stream, **kwargs):
            saved.add(candidates[0])
            stream.write(candidates[0]+'\n')
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            state_path = folder / 'state.sqlite3'
            with SourceState(state_path) as state:
                state.cached('test-site', lambda: ['9.9.9.9:80'])
            for number in (1, 2):
                output = folder / f'out{number}.txt'
                command = ['gerador_proxy.py', '--protocolo', 'http', '--latencia', '170', '--quantidade', '1', '--estado', str(state_path), '--sem-historico', '--saida', str(output)]
                with patch.object(sys, 'argv', command), patch.object(app.sites_proxy, 'collect_sites', side_effect=collect), patch.object(app, 'test_batch', side_effect=approve), patch.object(app, 'make_validator') as factory:
                    factory.return_value.direct_ips = {'1.1.1.1'}
                    app.main()
                self.assertEqual(output.read_text(), f'8.8.8.{number}:80\n')
        self.assertEqual(len(downloads), 2)

    def test_snapshot_updates_after_24_hours_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with SourceState(path) as state:
                with patch('estado_proxy.time.time', return_value=1000):
                    self.assertEqual(state.cached('source', lambda: ['8.8.8.8:80']), ['8.8.8.8:80'])
            with SourceState(path) as state:
                with patch('estado_proxy.time.time', return_value=1001):
                    self.assertEqual(state.cached('source', lambda: self.fail('cache válido não deve baixar')), ['8.8.8.8:80'])
                with patch('estado_proxy.time.time', return_value=87401):
                    self.assertEqual(state.cached('source', lambda: ['9.9.9.9:80']), ['9.9.9.9:80'])

    def test_empty_refresh_preserves_last_nonempty_snapshot_and_timestamp(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with SourceState(path) as state:
                with patch('estado_proxy.time.time', return_value=1000):
                    self.assertEqual(state.cached('source', lambda: ['8.8.8.8:80']), ['8.8.8.8:80'])
                with patch('estado_proxy.time.time', return_value=87401):
                    self.assertEqual(state.cached('source', lambda: []), ['8.8.8.8:80'])
                fetched_at, candidates = state.db.execute(
                    'SELECT fetched_at, candidates FROM snapshots WHERE source=?', ('source',)
                ).fetchone()
                self.assertEqual(fetched_at, 1000)
                self.assertEqual(json.loads(candidates), ['8.8.8.8:80'])
                with patch('estado_proxy.time.time', return_value=87402):
                    self.assertEqual(state.cached('source', lambda: ['9.9.9.9:80']), ['9.9.9.9:80'])

    def test_failed_forced_refresh_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with SourceState(path) as state:
                with patch('estado_proxy.time.time', return_value=1000):
                    self.assertEqual(state.cached('source', lambda: ['8.8.8.8:80']), ['8.8.8.8:80'])
                with patch('estado_proxy.time.time', return_value=1001):
                    with self.assertRaisesRegex(RuntimeError, 'fonte indisponível'):
                        state.cached('source', lambda: (_ for _ in ()).throw(RuntimeError('fonte indisponível')), force=True)
                    self.assertEqual(
                        state.cached('source', lambda: self.fail('snapshot válido não deve baixar')),
                        ['8.8.8.8:80'],
                    )
                fetched_at, candidates = state.db.execute(
                    'SELECT fetched_at, candidates FROM snapshots WHERE source=?', ('source',)
                ).fetchone()
                self.assertEqual(fetched_at, 1000)
                self.assertEqual(json.loads(candidates), ['8.8.8.8:80'])

    def test_refresh_does_not_make_tested_endpoints_new_again(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with SourceState(path) as state:
                state.record('http', '8.8.8.8:80', None)
            with SourceState(path) as state:
                pool = state.cached('source', lambda: ['8.8.8.8:80', '9.9.9.9:80'], force=True)
                self.assertEqual(state.unseen('http', pool), ['9.9.9.9:80'])
                self.assertEqual(state.unseen('socks5', pool), pool)

    def test_retesting_requires_explicit_interval(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'state.sqlite3') as state:
                with patch('estado_proxy.time.time', return_value=1000):
                    state.record('http', '8.8.8.8:80', 100)
                with patch('estado_proxy.time.time', return_value=1000+2*86400):
                    self.assertEqual(state.unseen('http', ['8.8.8.8:80']), [])
                    self.assertEqual(state.unseen('http', ['8.8.8.8:80'], retest_hours=24), [])

    def test_freeproxy_world_filters_protocol_and_combines_cells(self):
        body = '<table><tr><td>8.8.8.8</td><td><a>8080</a></td><td>BR</td><td>http https</td></tr><tr><td>9.9.9.9</td><td>1080</td><td>BR</td><td>socks5</td></tr></table>'
        self.assertEqual(sites.parse_table(body, 'http'), ['8.8.8.8:8080'])
        self.assertEqual(sites.parse_table(body, 'socks5'), ['9.9.9.9:1080'])

    def test_spys_decodes_only_restricted_numeric_xor_expressions(self):
        body = '<script>var a=1;b=9;c=0;d=1;</script><tr class=spy1xx><td>8.8.8.8<script>document.write(":"+(a^b)+(c^d)+(a^b)+(c^d))</script></td><td>HTTPS</td></tr>'
        self.assertEqual(sites.parse_spys(body, 'http'), ['8.8.8.8:8181'])
        self.assertEqual(sites.parse_spys(body, 'socks5'), [])

    def test_spys_unpacks_dictionary_without_executing_javascript(self):
        body = "<script>eval(function(){return p}('a=1;b=9;c=0;d=1;',36,14,'^^^^^^^^^^aa^bb^cc^dd'.split('^'),0,{}))</script>"
        body += '<tr><td>8.8.8.8<script>document.write(":"+(aa^bb)+(cc^dd)+(aa^bb)+(cc^dd))</script></td><td>HTTP</td></tr>'
        self.assertEqual(sites.parse_spys(body, 'http'), ['8.8.8.8:8181'])

    def test_rejected_candidates_are_also_persisted_by_validator(self):
        import gerador_proxy as app
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            with SourceState(path) as state:
                with (Path(folder) / 'out.txt').open('w') as stream:
                    app.test_batch(['8.8.8.8:80'], 'http', 170, 1, 1, set(), stream, lambda *args: None, on_tested=lambda candidate, latency: state.record('http', candidate, latency))
                state.flush()
            with SourceState(path) as state:
                self.assertEqual(state.unseen('http', ['8.8.8.8:80']), [])

    def test_proxy5_filters_brazil_and_understands_https_capability(self):
        payload = {'results': [{'ip_address': '8.8.8.8', 'port': 8080, 'protocols': ['HTTP', 'HTTPS'], 'country_code': 'BR', 'is_working': True}, {'ip_address': '9.9.9.9', 'port': 80, 'protocols': ['HTTP'], 'country_code': 'US', 'is_working': True}]}
        self.assertEqual(sites.parse_proxy5(payload, 'http'), ['8.8.8.8:8080'])

    def test_databay_accepts_https_rows_and_rejects_other_pages(self):
        body = ('<h1>Free Brazil Proxy List</h1>'
                '<tr><td><button aria-label="Details: https://129.151.38.112:443">https:// 129.151.38.112:443</button></td>'
                '<td><a title="Supports HTTPS">HTTPS</a></td><td>Elite</td></tr>'
                '<tr><td><button>131.0.91.158:3128</button></td><td><a title="Supports HTTP">HTTP</a></td><td>Unknown</td></tr>')
        with patch.object(sites, 'read_site', return_value=body):
            self.assertEqual(
                sites.fetch_site('https://databay.com/free-proxy-list/brazil', 'databay', 'http'),
                ['129.151.38.112:443', '131.0.91.158:3128'],
            )
            self.assertEqual(sites.fetch_site('https://databay.com/free-proxy-list/brazil', 'databay', 'socks5'), [])

    def test_country_json_accepts_list_payload_and_country_names(self):
        payload = [
            {'ip': '8.8.8.8', 'port': 8080, 'protocol': 'HTTPS', 'country': 'Brazil'},
            {'ip': '9.9.9.9', 'port': 1080, 'protocols': ['socks5'], 'country_code': 'br'},
            {'ip': '1.1.1.1', 'port': 80, 'protocol': 'http', 'country': 'Argentina'},
        ]
        self.assertEqual(sites.parse_country_json(payload, 'http'), ['8.8.8.8:8080'])
        self.assertEqual(sites.parse_country_json(payload, 'socks5'), ['9.9.9.9:1080'])

    def test_spys_handles_broken_dictionaries_and_challenge_pages(self):
        body = "<script>eval(function(){return p}('a=1;b=9;',36,99999,'^^'.split('^'),0,{}))</script>"
        body += '<tr><td>8.8.8.8<script>document.write(":"+(a^b)+(a^b)+(a^b)+(a^b)+(a^b)+(a^b))</script></td><td>HTTP</td></tr>'
        self.assertEqual(sites.parse_spys(body, 'http'), [])
        self.assertEqual(sites.parse_spys('<html><title>Just a moment...</title></html>', 'http'), [])
        self.assertEqual(sites.parse_spys('não é html', 'http'), [])

    def test_blocked_site_keeps_original_error_when_curl_is_absent(self):
        import urllib.error
        blocked = urllib.error.HTTPError('https://exemplo.com/lista', 403, 'Forbidden', {}, None)
        with patch.object(sites.urllib.request, 'urlopen', side_effect=blocked), \
                patch.object(sites.shutil, 'which', return_value=None):
            with self.assertRaises(urllib.error.HTTPError):
                sites.read_site('https://exemplo.com/lista')

    def test_shared_document_is_downloaded_once_across_adapters(self):
        body = '{"proxies": [{"ip": "8.8.8.8", "port": 80, "protocol": "HTTP", "country_code": "BR"}]}'
        definitions = (
            ('BR', 'https://exemplo.com/lista.json', 'country_json'),
            ('global', 'https://exemplo.com/lista.json', 'geo_json'),
        )
        with patch.object(sites, 'WEBSITES', definitions), patch.object(sites, 'read_site', return_value=body) as reading:
            values = sites.collect_sites('http', expand=True)
        self.assertEqual(values, ['8.8.8.8:80'])
        self.assertEqual(reading.call_count, 1)


if __name__ == '__main__':
    unittest.main()
