import io
import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

import fontes_proxy as sources


class SourceTests(unittest.TestCase):
    def test_json_api_filters_protocol_and_preserves_credentials(self):
        data = {'data': [{'ip': '8.8.8.8', 'port': 1080, 'protocols': ['socks5'], 'username': 'u', 'password': 'p@ss'}, {'ip': '9.9.9.9', 'port': 80, 'protocols': ['http']}]}
        self.assertEqual(sources.api_candidates(data, 'socks5', 'data'), ['u:p%40ss@8.8.8.8:1080'])

    def test_dns_resolves_all_public_addresses_and_filters_private(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 1080)) for ip in ('8.8.8.8', '9.9.9.9', '10.0.0.1', '8.8.8.8')]
        with patch.object(socket, 'getaddrinfo', return_value=answers):
            result = sources.resolve_entries(['socks5://user:p%40ss@proxy.example:1080'], 'socks5')
        self.assertEqual(result, ['user:p%40ss@8.8.8.8:1080', 'user:p%40ss@9.9.9.9:1080'])

    def test_failed_dns_does_not_drop_other_endpoints(self):
        with patch.object(socket, 'getaddrinfo', side_effect=socket.gaierror('not found')):
            result = sources.resolve_entries(['missing.example:80', '8.8.8.8:80'], 'http')
        self.assertEqual(result, ['8.8.8.8:80'])

    def test_history_only_returns_matching_protocol_recent_approvals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'history.json'
            history = sources.ProxyHistory(path)
            history.approved('http', '8.8.8.8:80', 120)
            history.approved('socks5', '9.9.9.9:1080', 100)
            reloaded = sources.ProxyHistory(path)
            self.assertEqual(reloaded.candidates('http'), ['8.8.8.8:80'])
            self.assertEqual(reloaded.candidates('http', now=time.time()+8*86400), [])
            self.assertEqual(json.loads(path.read_text())['http']['8.8.8.8:80']['successes'], 1)

    def test_corrupt_history_is_preserved_and_does_not_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'history.json'
            path.write_text('invalid json')
            with self.assertRaises(ValueError):
                sources.ProxyHistory(path)
            self.assertEqual(path.read_text(), 'invalid json')

    def test_api_headers_can_come_from_environment(self):
        definition = {'url': 'https://example.com/api?protocol={protocol}', 'format': 'json', 'data_field': 'data', 'headers_env': {'api-token': 'TEST_PROXY_TOKEN'}}
        payload = io.BytesIO(b'{"data":[{"host":"8.8.8.8","port":80}]}')
        with patch.dict(os.environ, {'TEST_PROXY_TOKEN': 'test-secret'}):
            with patch.object(sources.urllib.request, 'urlopen', return_value=payload) as opening:
                self.assertEqual(sources.fetch_api(definition, 'http'), ['8.8.8.8:80'])
        self.assertEqual(opening.call_args.args[0].get_header('Api-token'), 'test-secret')

    def test_infrastructure_generator_creates_valid_manifest_and_client_acl(self):
        import infra_proxy
        with tempfile.TemporaryDirectory() as folder:
            infra_proxy.generate('proxy.example.com', '8.8.8.8/32', Path(folder))
            config = (Path(folder) / '3proxy.cfg').read_text()
            self.assertIn('auth iponly', config)
            self.assertIn('allow * 8.8.8.8/32 * 443', config)
            self.assertIn('deny *', config)
            manifest = json.loads((Path(folder) / 'endpoints.json').read_text())
            self.assertEqual({row['protocol'] for row in manifest}, {'http', 'socks4', 'socks5'})
            self.assertTrue((Path(folder) / 'compose.yaml').is_file())

    def test_endpoint_is_strict_about_malformed_and_hostile_values(self):
        self.assertEqual(sources.endpoint('8.8.8.8:80', 'http').render(), '8.8.8.8:80')
        self.assertEqual(sources.endpoint('http://ExAmPle.COM:8080/', 'http').host, 'example.com')
        self.assertEqual(
            sources.endpoint('http://usu%C3%A1rio:se%20nha@8.8.8.8:8080', 'http').render(),
            'usu%C3%A1rio:se%20nha@8.8.8.8:8080',
        )
        for value in (
            '8.8.8.8:80 Brazil', '8.8.8.8', '8.8.8.8:0', '8.8.8.8:70000', 'https://8.8.8.8:443',
            'socks5://8.8.8.8:1080', '8.8.8.8:80/lista', '999.1.2.3:80', '8.8.8.8:80?x=1', '', '\ufeff',
            '8.8.8.8\t:80', '1.2.3.4:8O80', None, 'http://8.8.8.8:80\r\nX-Injected: 1',
        ):
            with self.assertRaises(ValueError):
                sources.endpoint(value, 'http')

    def test_public_ipv4_filters_private_reserved_and_invalid_hosts(self):
        for value in ('127.0.0.1', '10.0.0.1', '192.168.1.1', '100.64.0.1', '172.16.0.1', '169.254.1.1',
                      '224.0.0.1', '240.0.0.1', '0.0.0.0', '255.255.255.255', '8.8.8.999', 'proxy.example.com', '', None, 8):
            self.assertFalse(sources.public_ipv4(value), value)
        self.assertTrue(sources.public_ipv4('8.8.8.8'))
        self.assertTrue(sources.public_ipv4(' 1.1.1.1 '))
        self.assertTrue(sources.public_ipv4(sources.ipaddress.IPv4Address('9.9.9.9')))

    def test_api_candidates_understands_published_protocol_variants(self):
        payload = {'data': [
            {'ip': '8.8.8.8', 'port': ' 8080 ', 'protocols': ['HTTPS']},
            {'host': '8.8.4.4', 'port': 1080, 'protocol': 'socks5h', 'username': 'u', 'password': 'p'},
            {'address': '1.2.3.4:3128', 'protocols': ['http']},
            {'url': 'http://user:pw@9.9.9.9:8000', 'protocols': ['http']},
            {'ip': '8.8.8.8', 'port': True, 'protocols': ['http']},
            {'ip': '8.8.8.8', 'port': 80, 'protocols': 'http', 'username': ''},
            {'ip': None, 'port': 80},
            'plain.example:80',
        ]}
        self.assertEqual(
            sources.api_candidates(payload, 'http', 'data'),
            ['8.8.8.8:8080', '1.2.3.4:3128', 'user:pw@9.9.9.9:8000', '8.8.8.8:80', 'plain.example:80'],
        )
        self.assertEqual(sources.api_candidates(payload, 'socks5', 'data'), ['u:p@8.8.4.4:1080', 'plain.example:80'])
        self.assertEqual(sources.api_candidates(payload, 'socks4', 'data'), ['plain.example:80'])

    def test_api_candidates_rejects_broken_payloads_with_friendly_errors(self):
        with self.assertRaisesRegex(ValueError, 'lista'):
            sources.api_candidates({'data': {'ip': '8.8.8.8'}}, 'http', 'data')
        with self.assertRaisesRegex(ValueError, 'campo JSON não encontrado'):
            sources.api_candidates({'outro': []}, 'http', 'data')
        with self.assertRaisesRegex(ValueError, 'lista'):
            sources.api_candidates(42, 'http')
        self.assertEqual(sources.api_candidates({'data': [None, 3, {'ip': '8.8.8.8', 'port': 'x'}]}, 'http', 'data'), [])

    def test_fetch_api_validates_timeout_size_and_json(self):
        with patch.object(sources.urllib.request, 'urlopen', return_value=io.BytesIO(b'nao e json')) as opening:
            with self.assertRaisesRegex(ValueError, 'JSON'):
                sources.fetch_api({'url': 'https://example.com/a?protocol={protocol}', 'format': 'json', 'timeout': 5}, 'http')
        self.assertEqual(opening.call_args.kwargs['timeout'], 5)
        with self.assertRaisesRegex(ValueError, 'timeout'):
            sources.fetch_api({'url': 'https://example.com/a', 'timeout': 999}, 'http')
        with patch.object(sources, 'MAX_RESPONSE_BYTES', 8):
            with patch.object(sources.urllib.request, 'urlopen', return_value=io.BytesIO(b'123456789')):
                with self.assertRaisesRegex(ValueError, '8 MB'):
                    sources.fetch_api({'url': 'https://example.com/a'}, 'http')

    def test_collect_apis_reports_status_without_leaking_provider_urls(self):
        import contextlib
        import http.client
        import urllib.error
        blocked = urllib.error.HTTPError('https://api.example.com/?token=segredo', 403, 'Forbidden', {}, None)
        definitions = (
            {'name': 'bloqueada', 'url': 'https://api.example.com/?token=segredo'},
            {'name': 'quebrada', 'url': 'https://api.example.com/quebrada'},
            {'name': 'ok', 'url': 'https://api.example.com/ok'},
        )
        output = io.StringIO()
        with patch.object(sources, 'fetch_api', side_effect=[blocked, http.client.IncompleteRead(b'x'), ['8.8.8.8:80']]):
            with contextlib.redirect_stdout(output):
                self.assertEqual(sources.collect_apis(definitions, 'http'), ['8.8.8.8:80'])
        printed = output.getvalue()
        self.assertIn('[API indisponível] bloqueada: HTTPError 403', printed)
        self.assertIn('[API indisponível] quebrada: IncompleteRead', printed)
        self.assertNotIn('segredo', printed)

    def test_config_validation_is_friendly_and_strict(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fontes.json'
            path.write_text('{invalido', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'JSON de configuração inválido'):
                sources.load_config(path)
            path.write_text(json.dumps({'apis': [{'url': 'ftp://example.com/lista.txt'}]}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'http:// ou https://'):
                sources.load_config(path)
            path.write_text(json.dumps({'apis': [{'url': 'https://example.com/l', 'timeout': 0}]}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'timeout'):
                sources.load_config(path)
            good = {
                'apis': [{'url': 'https://example.com/l', 'format': 'auto', 'timeout': 15}],
                'hosts': ['socks5://proxy.example:1080'],
                'infra_manifests': ['endpoints.json'],
            }
            path.write_text(json.dumps(good), encoding='utf-8-sig')
            self.assertEqual(sources.load_config(path), good)

    def test_history_accepts_bom_and_rejects_non_finite_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'history.json'
            record = {'http': {'8.8.8.8:80': {'latency_ms': 120, 'checked_at': time.time(), 'successes': 2}}}
            path.write_text(json.dumps(record), encoding='utf-8-sig')
            self.assertEqual(sources.ProxyHistory(path).candidates('http'), ['8.8.8.8:80'])
            broken = {'http': {'8.8.8.8:80': {'latency_ms': float('nan'), 'checked_at': 1, 'successes': 2}}}
            path.write_text(json.dumps(broken), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'registro de histórico inválido'):
                sources.ProxyHistory(path)
            path.write_text(json.dumps({'http': {'8.8.8.8:80': 5}}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'registro de histórico inválido'):
                sources.ProxyHistory(path)
            path.write_text(json.dumps({'gopher': {}}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'histórico inválido'):
                sources.ProxyHistory(path)

    def test_repeated_hostnames_are_resolved_only_once(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 1080))]
        with patch.object(socket, 'getaddrinfo', return_value=answers) as resolving:
            result = sources.resolve_entries(['proxy.example:1080', 'proxy.example:1080', 'PROXY.example:1080', None, 7], 'socks5')
        self.assertEqual(result, ['8.8.8.8:1080'])
        self.assertEqual(resolving.call_count, 1)

    def test_inventory_accepts_manifest_wrappers_and_ignores_bad_files(self):
        import contextlib
        with tempfile.TemporaryDirectory() as folder:
            wrapped = Path(folder) / 'endpoints.json'
            wrapped.write_text(json.dumps({'proxies': [
                {'protocol': 'http', 'host': '8.8.8.8', 'port': 3128},
                {'protocol': 'socks5', 'host': '9.9.9.9', 'port': 1080},
            ]}), encoding='utf-8')
            single = Path(folder) / 'unico.json'
            single.write_text(json.dumps({'protocol': 'http', 'host': '1.1.1.1', 'port': 80}), encoding='utf-8')
            broken = Path(folder) / 'broken.json'
            broken.write_text('{', encoding='utf-8')
            missing = Path(folder) / 'ausente.json'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(sources.read_inventory([broken, missing, wrapped, single], 'http'), ['8.8.8.8:3128', '1.1.1.1:80'])
                self.assertEqual(sources.read_inventory([wrapped], 'socks5'), ['9.9.9.9:1080'])
            printed = output.getvalue()
            self.assertIn('[inventário indisponível] broken.json', printed)
            self.assertIn('[inventário indisponível] ausente.json', printed)

    def test_infrastructure_generator_validates_inputs_and_manifest_is_consumed(self):
        import infra_proxy
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            with self.assertRaisesRegex(ValueError, 'IPv4 ou hostname'):
                infra_proxy.generate('proxy example', '8.8.8.8/32', target)
            with self.assertRaisesRegex(ValueError, 'IPv4 ou hostname'):
                infra_proxy.generate('999.1.2.3', '8.8.8.8/32', target)
            with self.assertRaisesRegex(ValueError, '0.0.0.0/0'):
                infra_proxy.generate('proxy.example.com', '0.0.0.0/0', target)
            with self.assertRaisesRegex(ValueError, 'faixa do cliente inválida'):
                infra_proxy.generate('proxy.example.com', 'nao e rede', target)
            self.assertEqual(list(target.iterdir()), [])
            infra_proxy.generate('PROXY.example.com', '203.0.113.7', target)
            config = (target / '3proxy.cfg').read_text(encoding='utf-8')
            self.assertIn('allow * 203.0.113.7/32 * 443', config)
            self.assertIn('deny * * 0.0.0.0/8,10.0.0.0/8,100.64.0.0/10', config)
            manifest = json.loads((target / 'endpoints.json').read_text(encoding='utf-8'))
            self.assertEqual([row['host'] for row in manifest], ['proxy.example.com'] * 3)
            with self.assertRaisesRegex(FileExistsError, 'já contém'):
                infra_proxy.generate('proxy.example.com', '203.0.113.7', target)
            answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 3128))]
            with patch.object(socket, 'getaddrinfo', return_value=answers):
                self.assertEqual(sources.read_inventory([target / 'endpoints.json'], 'http'), ['8.8.8.8:3128'])
                self.assertEqual(sources.read_inventory([target / 'endpoints.json'], 'socks5'), ['8.8.8.8:1080'])


if __name__ == '__main__':
    unittest.main()
