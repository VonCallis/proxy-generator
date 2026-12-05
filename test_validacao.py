import io
from pathlib import Path
import socket
import tempfile
import threading
import unittest
import sys
from unittest.mock import patch

from validacao_proxy import Validator, Reply, Transport, ValidationResult, RequestFailure
from relatorio_proxy import ReportBundle
import gerador_proxy as app


class FakeTransport:
    def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
        if 'ipify' in url:
            return Reply(200, {}, b'{"ip":"8.8.8.8"}', 50, url)
        if 'cloudflare' in url:
            return Reply(200, {}, b'h=www.cloudflare.com\nip=8.8.8.8\n', 60, url)
        return Reply(200, {}, b'pagina esperada', 70, url)


class ValidationTests(unittest.TestCase):
    def test_usage_script_retries_a_transient_network_failure(self):
        import usar_proxies
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            listing = folder / 'proxy.urls.txt'
            listing.write_text('socks4://8.8.8.8:1080\n')
            output = folder / 'page.html'
            command = ['usar_proxies.py', '--lista', str(listing), '--url', 'https://example.com/', '--saida', str(output)]
            with patch.object(sys, 'argv', command), patch.object(usar_proxies, 'Transport') as factory, patch.object(usar_proxies.time, 'sleep'):
                factory.return_value.request.side_effect = [RequestFailure('timeout', 'tcp'), Reply(200, {}, b'expected page', 25, 'https://example.com/')]
                self.assertEqual(usar_proxies.main(), 0)
                self.assertEqual(factory.return_value.request.call_count, 2)
            self.assertEqual(output.read_bytes(), b'expected page')

    def test_real_exit_and_target_content_are_required(self):
        validator = Validator(FakeTransport(), direct_ips={'1.1.1.1'}, target='https://example.com/', expected_text='esperada')
        result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, validator, 2)
        self.assertTrue(result.ok)
        self.assertEqual(result.exit_ip, '8.8.8.8')
        self.assertEqual(result.samples_ms, [70, 70])
        self.assertEqual(len(set(result.identity_services)), 2)
        self.assertEqual(result.target_status, 200)
        self.assertEqual(result.median_ms, 70)

    def test_same_exit_as_direct_connection_is_rejected(self):
        validator = Validator(FakeTransport(), direct_ips={'8.8.8.8'})
        result = validator('8.8.8.8:80', 'http', 170, None)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'mesma_saida')

    def test_blocked_target_is_not_approved(self):
        class Blocked(FakeTransport):
            def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
                if 'example.com' in url:
                    return Reply(403, {}, b'Forbidden', 40, url)
                return super().request(candidate, protocol, url, max_ms, body_limit)
        result = Validator(Blocked(), direct_ips={'1.1.1.1'}, target='https://example.com/')('8.8.8.8:80', 'http', 170, None)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'http_403')

    def test_unexpected_target_content_is_rejected_even_with_status_200(self):
        result = Validator(FakeTransport(), direct_ips={'1.1.1.1'}, target='https://example.com/', expected_text='missing')('8.8.8.8:80', 'http', 170, None)
        self.assertEqual(result.error, 'conteudo_inesperado')

    def test_changing_exit_between_confirmations_is_rejected(self):
        results = iter([ValidationResult(True, 10, '8.8.8.8'), ValidationResult(True, 20, '9.9.9.9')])
        result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: next(results), 2)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'saida_variavel')

    def test_export_counts_distinct_exits_and_records_diagnostics(self):
        def checker(candidate, *args):
            if candidate.startswith('bad'):
                return ValidationResult(False, error='timeout', stage='tcp')
            exit_ip = '9.9.9.9' if candidate.startswith('last') else '8.8.8.8'
            return ValidationResult(True, 20, exit_ip)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'approved.txt'
            with ReportBundle(path, {'protocol': 'http'}) as report:
                with path.open('x') as output:
                    app.test_batch(['bad:80', 'one:80', 'same:80', 'last:80'], 'http', 170, 2, 1, set(), output, checker, on_result=report.record, seen_exits=set())
            self.assertEqual(path.read_text().splitlines(), ['one:80', 'last:80'])
            self.assertEqual(len(report.approved), 2)
            self.assertEqual(report.failures['timeout'], 1)
            self.assertEqual(report.failures['saida_duplicada'], 1)
            self.assertTrue(path.with_suffix('.json').is_file())
            self.assertTrue(path.with_suffix('.csv').is_file())
            self.assertEqual(path.with_suffix('.urls.txt').read_text().splitlines(), ['http://one:80', 'http://last:80'])

    def test_transport_rejects_truncated_http_body(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            def serve():
                connection, _ = server.accept()
                with connection:
                    connection.recv(4096)
                    connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort')
            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            transport = Transport(app.negotiate)
            with self.assertRaises(RequestFailure) as raised:
                transport.request(f'127.0.0.1:{server.getsockname()[1]}', 'http', 'http://example.com/', 2000)
            self.assertEqual(raised.exception.reason, 'resposta_incompleta')
            worker.join(3)


if __name__ == '__main__':
    unittest.main()
