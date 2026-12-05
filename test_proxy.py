import socket
import tempfile
import threading
import time
import unittest
import ipaddress
import random
import base64
from pathlib import Path
from unittest.mock import patch

import gerador_proxy as app


class ProxyTests(unittest.TestCase):
    def test_authenticated_http_and_socks5_negotiation(self):
        class FakeSocket:
            def __init__(self, reply):
                self.reply = bytearray(reply)
                self.sent = bytearray()
            def settimeout(self, timeout):
                pass
            def sendall(self, data):
                self.sent.extend(data)
            def recv(self, count):
                result = bytes(self.reply[:count])
                del self.reply[:count]
                return result
        http = FakeSocket(b'HTTP/1.1 200 OK\r\n\r\n')
        app.negotiate(http, 'http', 'example.com', None, time.monotonic()+2, 'user', 'pass')
        self.assertIn(b'Proxy-Authorization: Basic '+base64.b64encode(b'user:pass'), http.sent)
        socks = FakeSocket(b'\x05\x02\x01\x00\x05\x00\x00\x01'+b'\x00'*6)
        app.negotiate(socks, 'socks5', 'example.com', None, time.monotonic()+2, 'user', 'pass')
        self.assertTrue(socks.sent.startswith(b'\x05\x02\x00\x02\x01\x04user\x04pass'))
        denied = FakeSocket(b'\x05\x02\x01\x01')
        with self.assertRaises(ConnectionError):
            app.negotiate(denied, 'socks5', 'example.com', None, time.monotonic()+2, 'user', 'wrong')

    def test_history_requires_explicit_mode_and_is_revalidated(self):
        candidates, counts = app.build_candidates('http', 'historico', history=['8.8.8.8:80'])
        self.assertEqual(candidates[0], '8.8.8.8:80')
        self.assertEqual(counts['histórico'], 1)
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'out.txt'
            with output.open('w') as stream:
                app.test_batch(candidates, 'http', 170, 1, 1, set(), stream, lambda *args: None)
            self.assertEqual(output.read_text(), '')

    def test_approval_callback_only_receives_valid_results(self):
        approved = []
        with tempfile.TemporaryDirectory() as folder:
            with (Path(folder) / 'out.txt').open('w') as stream:
                app.test_batch(['bad:80', '8.8.8.8:80'], 'http', 170, 1, 1, set(), stream, lambda candidate, *args: None if candidate.startswith('bad') else 20, on_approved=lambda candidate, latency: approved.append((candidate, latency)))
        self.assertEqual(approved, [('8.8.8.8:80', 20)])

    def test_numeric_generation_exhausts_small_range_without_duplicates(self):
        candidates = app.generate_numeric(100, (1080, 8080), ('8.8.8.8/32',), random.Random(7))
        self.assertEqual(set(candidates), {'8.8.8.8:1080', '8.8.8.8:8080'})
        self.assertEqual(len(candidates), 2)

    def test_numeric_generation_filters_private_and_reserved_addresses(self):
        self.assertEqual(app.generate_numeric(10, (80,), ('127.0.0.0/30',), random.Random(1)), [])
        candidates = app.generate_numeric(100, (1080,), rng=random.Random(1))
        self.assertEqual(len(candidates), 100)
        self.assertEqual(len(set(candidates)), 100)
        self.assertTrue(all(ipaddress.ip_address(c.split(':')[0]).is_global for c in candidates))

    def test_numeric_generation_handles_overlapping_ranges(self):
        candidates = app.generate_numeric(20, (80, 80), ('8.8.8.8/32', '8.8.8.8/32'), random.Random(2))
        self.assertEqual(candidates, ['8.8.8.8:80'])

    def test_multicast_is_never_treated_as_a_proxy(self):
        self.assertEqual(app.parse_candidates('224.0.0.1:1080', 'socks5'), [])
        self.assertEqual(app.generate_numeric(10, (1080,), ('224.0.0.0/30',), random.Random(3)), [])

    def test_merge_interleaves_sources_and_removes_duplicates(self):
        result = app.merge_candidates(['a', 'b', 'c'], ['a', 'd'], ['e', 'f'])
        self.assertEqual(result, ['a', 'e', 'b', 'd', 'f', 'c'])

    def test_numeric_only_does_not_download_public_lists(self):
        with patch.object(app, 'collect', side_effect=AssertionError('não deve coletar')):
            candidates, counts = app.build_candidates('socks5', 'numerico', numeric_count=2, networks=('8.8.8.8/32',), ports=(1080, 1081))
        self.assertEqual(set(candidates), {'8.8.8.8:1080', '8.8.8.8:1081'})
        self.assertEqual(counts['numéricos'], 2)

    def test_mixed_inputs_all_reach_same_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'entrada.txt'
            path.write_text('socks5://8.8.8.8:1080\n9.9.9.9:1080\n127.0.0.1:1080', encoding='utf-8')
            with patch.object(app, 'collect', return_value=['1.1.1.1:1080']):
                with patch.object(app, 'download_source', return_value=['4.2.2.2:1080']):
                    candidates, counts = app.build_candidates('socks5', 'misto', files=(path,), urls=('https://example.com/list',), numeric_count=1, networks=('8.8.8.8/32',), ports=(1080,))
        self.assertEqual(set(candidates), {'1.1.1.1:1080', '8.8.8.8:1080', '9.9.9.9:1080', '4.2.2.2:1080'})
        self.assertEqual(len(candidates), 4)
        self.assertEqual(counts['arquivos'], 2)

    def test_parser_rejects_invalid_and_private_addresses(self):
        raw = 'socks5://8.8.8.8:1080\n8.8.8.8:1080\n127.0.0.1:80\n10.0.0.1:80\n1.1.1.1:70000\nhttp://9.9.9.9:80\ninvalid'
        self.assertEqual(app.parse_candidates(raw, 'socks5'), ['8.8.8.8:1080'])

    def test_collection_keeps_source_priority_and_removes_duplicates(self):
        def download(url, protocol):
            if 'priority' in url:
                time.sleep(0.02)
                return ['9.9.9.9:80', '8.8.8.8:80']
            return ['8.8.8.8:80', '1.1.1.1:80']
        with patch.object(app, 'SOURCES', ('https://priority/{protocol}', 'https://secondary/{protocol}')):
            with patch.object(app, 'download_source', side_effect=download):
                self.assertEqual(app.collect('http'), ['9.9.9.9:80', '8.8.8.8:80', '1.1.1.1:80'])

    def test_parser_preserves_fastest_first_order(self):
        raw = '9.9.9.9:80\n8.8.8.8:80\n9.9.9.9:80\n1.1.1.1:80'
        self.assertEqual(app.parse_candidates(raw, 'http'), ['9.9.9.9:80', '8.8.8.8:80', '1.1.1.1:80'])

    def test_protocol_handshakes(self):
        for protocol in ('http', 'socks4', 'socks5'):
            with self.subTest(protocol=protocol):
                errors = []
                with socket.socket() as listener:
                    listener.bind(('127.0.0.1', 0))
                    listener.listen()
                    def server():
                        try:
                            conn, _ = listener.accept()
                            with conn:
                                conn.settimeout(2)
                                if protocol == 'http':
                                    request = b''
                                    while not request.endswith(b'\r\n\r\n'):
                                        request += conn.recv(1)
                                    self.assertIn(b'CONNECT example.com:443 HTTP/1.1', request)
                                    reply = b'HTTP/1.1 200 Connection established\r\n\r\n'
                                elif protocol == 'socks4':
                                    self.assertEqual(app.recv_exact(conn, 9, time.monotonic()+2), b'\x04\x01\x01\xbb\x01\x01\x01\x01\x00')
                                    reply = b'\x00\x5a\x00\x00\x00\x00\x00\x00'
                                else:
                                    self.assertEqual(app.recv_exact(conn, 3, time.monotonic()+2), b'\x05\x01\x00')
                                    conn.sendall(b'\x05\x00')
                                    self.assertEqual(app.recv_exact(conn, 18, time.monotonic()+2), b'\x05\x01\x00\x03\x0bexample.com\x01\xbb')
                                    reply = b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00'
                                for byte in reply:
                                    conn.sendall(bytes([byte]))
                        except Exception as exc:
                            errors.append(exc)
                    worker = threading.Thread(target=server, daemon=True)
                    worker.start()
                    with socket.create_connection(listener.getsockname(), timeout=2) as client:
                        app.negotiate(client, protocol, 'example.com', '1.1.1.1', time.monotonic()+2)
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, [])

    def test_save_only_approved_and_never_exceed_goal(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result.txt'
            def probe(candidate, *args):
                return None if candidate == 'bad:80' else 20.0
            with output.open('w', encoding='utf-8') as stream:
                saved = set()
                app.test_batch(['bad:80'] + [f'8.8.8.{n}:80' for n in range(1, 10)], 'http', 170, 3, 4, saved, stream, probe)
            lines = output.read_text().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(len(set(lines)), 3)
            self.assertNotIn('bad:80', lines)

    def test_unstable_proxy_is_not_saved_after_failed_confirmation(self):
        calls = {}
        def unstable(candidate, *args):
            calls[candidate] = calls.get(candidate, 0) + 1
            return 10.0 if calls[candidate] == 1 else None
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result.txt'
            with output.open('w', encoding='utf-8') as stream:
                app.test_batch(['8.8.8.8:80'], 'http', 170, 1, 1, set(), stream, unstable)
            self.assertEqual(output.read_text(), '')
            self.assertEqual(calls['8.8.8.8:80'], 2)


if __name__ == '__main__':
    unittest.main()
