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


if __name__ == '__main__':
    unittest.main()
