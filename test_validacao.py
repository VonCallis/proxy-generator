import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
import sys
from unittest.mock import patch

from validacao_proxy import (
    DeadlineReader,
    Reply,
    RequestFailure,
    Transport,
    ValidationResult,
    Validator,
    identity,
    validate_url,
)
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
        self.assertIsNone(result.exit_ip)

    def test_direct_ip_is_absent_from_rejected_proxy_reports(self):
        validator = Validator(FakeTransport(), direct_ips={'8.8.8.8'})
        candidate = '1.1.1.1:8080'
        result = validator(candidate, 'http', 170)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            context = {'protocol': 'http', 'direct_ips': ['8.8.8.8', '2001:db8::1']}
            with ReportBundle(path, context) as report:
                report.record(candidate, result, False)
            self.assertIn('mesma_saida', path.with_suffix('.diagnostico.jsonl').read_text())
            for file in path.parent.iterdir():
                data = file.read_bytes()
                for private in (b'direct_ips', b'8.8.8.8', b'2001:db8::1'):
                    self.assertNotIn(private, data, file.name)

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


class FakeSocket:
    def __init__(self, reply):
        self.reply = bytearray(reply)
        self.sent = bytearray()
        self.timeout = None

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, count):
        result = bytes(self.reply[:count])
        del self.reply[:count]
        return result


def read_request(connection):
    data = b''
    while b'\r\n\r\n' not in data:
        chunk = connection.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


class LocalServer:
    """Servidor TCP local descartável: testes 100% offline."""

    def __init__(self, handler, connections=1):
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.listener.settimeout(3)
        self.port = self.listener.getsockname()[1]
        self.requests = []
        self.errors = []
        self.handler = handler
        self.connections = connections
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        try:
            for index in range(self.connections):
                connection, _ = self.listener.accept()
                with connection:
                    connection.settimeout(2)
                    try:
                        self.requests.append(self.handler(connection, index))
                    except Exception as exc:
                        self.errors.append(exc)
        except OSError:
            pass
        finally:
            try:
                self.listener.close()
            except OSError:
                pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        try:
            self.listener.close()
        except OSError:
            pass
        self.thread.join(4)


class UrlIdentityTests(unittest.TestCase):
    def test_validate_url_reports_invalid_ports_controls_and_hosts(self):
        for value, expected in (
            ('http://example.com:99999/', 'porta'),
            ('http://example.com:abc/', 'porta'),
            ('http://example.com:0/', 'porta'),
            ('http://user:pass@example.com/', 'credenciais'),
            ('ftp://example.com/', 'HTTP/HTTPS'),
            ('http://exa mple.com/', 'host'),
            ('https://example.com/\nX', 'URL inválida'),
            ('http://[::1/', 'URL inválida'),
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as raised:
                    validate_url(value)
                self.assertIn(expected, str(raised.exception))
        with self.assertRaises(ValueError):
            validate_url(None)
        self.assertEqual(validate_url('https://example.com/path?x=1'), 'https://example.com/path?x=1')
        self.assertEqual(validate_url('https://[2606:4700:4700::1111]/'), 'https://[2606:4700:4700::1111]/')
        self.assertEqual(validate_url('http://exämple.com/'), 'http://exämple.com/')

    def test_identity_requires_public_string_addresses_from_expected_services(self):
        ipify = 'https://api.ipify.org?format=json'
        cloudflare = 'https://www.cloudflare.com/cdn-cgi/trace'
        self.assertEqual(identity(Reply(200, {}, b'{"ip":"8.8.8.8"}', 1, ipify), ipify), '8.8.8.8')
        self.assertEqual(identity(Reply(200, {}, b'h=www.cloudflare.com\nip=8.8.8.8\n', 1, cloudflare), cloudflare), '8.8.8.8')
        self.assertEqual(identity(Reply(200, {}, b'h=www.cloudflare.com\nip= 8.8.8.8 \n', 1, cloudflare), cloudflare), '8.8.8.8')
        # 134744072 == 8.8.8.8, mas um JSON com inteiro não é um endereço textual válido.
        for url, body in (
            (ipify, b'{"ip": 134744072}'),
            (ipify, b'{"ip":"not-an-ip"}'),
            (ipify, b'not json'),
            (ipify, b'{"ip":"10.0.0.1"}'),
            (cloudflare, b'h=evil.example\nip=8.8.8.8\n'),
            (cloudflare, b'h=www.cloudflare.com\n'),
        ):
            with self.subTest(body=body):
                with self.assertRaises(RequestFailure) as raised:
                    identity(Reply(200, {}, body, 1, url), url)
                self.assertEqual(raised.exception.reason, 'ip_saida_invalido')
                self.assertEqual(raised.exception.stage, 'ip_saida')
        with self.assertRaises(RequestFailure) as raised:
            identity(Reply(403, {}, b'', 1, cloudflare), cloudflare)
        self.assertEqual(raised.exception.reason, 'http_403')
        self.assertEqual(raised.exception.status, 403)


class TransportTests(unittest.TestCase):
    def test_transport_rejects_invalid_candidate_endpoint(self):
        with self.assertRaises(RequestFailure) as raised:
            Transport(app.negotiate).request('not-a-valid-endpoint', 'http', 'http://example.com/', 1000)
        self.assertEqual(raised.exception.reason, 'endpoint_invalido')
        self.assertEqual(raised.exception.stage, 'tcp')

    def test_transport_sends_absolute_url_through_http_proxy_and_decodes_chunked_body(self):
        response = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n'
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(response))[0]) as server:
            reply = Transport(app.negotiate).request(
                f'127.0.0.1:{server.port}', 'http', 'http://example.com/path?q=1', 2000
            )
        self.assertEqual(server.errors, [])
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, b'hello world')
        self.assertEqual(reply.url, 'http://example.com/path?q=1')
        request = server.requests[0]
        self.assertTrue(request.startswith(b'GET http://example.com/path?q=1 HTTP/1.1\r\n'))
        self.assertIn(b'Host: example.com\r\n', request)
        self.assertIn(b'Connection: close\r\n', request)

    def test_transport_direct_http_request_uses_origin_form_and_host_port(self):
        response = b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok'
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(response))[0]) as server:
            url = f'http://127.0.0.1:{server.port}/hello?x=1'
            reply = Transport(app.negotiate).request(None, 'http', url, 2000)
            self.assertEqual(server.errors, [])
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, b'ok')
        request = server.requests[0]
        self.assertTrue(request.startswith(b'GET /hello?x=1 HTTP/1.1\r\n'))
        self.assertIn(f'Host: 127.0.0.1:{server.port}\r\n'.encode('ascii'), request)

    def test_transport_rejects_bodies_above_limit(self):
        response = b'HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n' + b'x' * 20
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(response))[0]) as server:
            with self.assertRaises(RequestFailure) as raised:
                Transport(app.negotiate).request(
                    f'127.0.0.1:{server.port}', 'http', 'http://example.com/', 2000, body_limit=10
                )
        self.assertEqual(raised.exception.reason, 'corpo_excedido')
        self.assertEqual(raised.exception.status, 200)

    def test_transport_follows_redirects_and_rejects_invalid_redirect_targets(self):
        responses = [
            b'HTTP/1.1 302 Found\r\nLocation: /final\r\nContent-Length: 0\r\n\r\n',
            b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\ndone',
        ]
        with LocalServer(
            lambda connection, index: (read_request(connection), connection.sendall(responses[index]))[0],
            connections=2,
        ) as server:
            reply = Transport(app.negotiate).request(
                f'127.0.0.1:{server.port}', 'http', 'http://example.com/start', 2000
            )
        self.assertEqual(server.errors, [])
        self.assertEqual(reply.url, 'http://example.com/final')
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body, b'done')
        self.assertEqual(len(server.requests), 2)
        self.assertTrue(server.requests[0].startswith(b'GET http://example.com/start HTTP/1.1\r\n'))
        self.assertTrue(server.requests[1].startswith(b'GET http://example.com/final HTTP/1.1\r\n'))

        invalid = b'HTTP/1.1 302 Found\r\nLocation: ftp://example.com/file\r\nContent-Length: 0\r\n\r\n'
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(invalid))[0]) as server:
            with self.assertRaises(RequestFailure) as raised:
                Transport(app.negotiate).request(
                    f'127.0.0.1:{server.port}', 'http', 'http://example.com/start', 2000
                )
        self.assertEqual(raised.exception.reason, 'redirecionamento_invalido')
        self.assertEqual(raised.exception.status, 302)

    def test_transport_classifies_proxy_407_as_authentication(self):
        response = b'HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n'
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(response))[0]) as server:
            with self.assertRaises(RequestFailure) as raised:
                Transport(app.negotiate).request(
                    f'127.0.0.1:{server.port}', 'http', 'http://example.com/', 2000
                )
        self.assertEqual(raised.exception.reason, 'autenticacao')
        self.assertEqual(raised.exception.stage, 'resposta')
        self.assertEqual(raised.exception.status, 407)

    def test_transport_enforces_deadline_and_classifies_timeout(self):
        def slow(connection, index):
            data = read_request(connection)
            connection.sendall(b'HTTP/1.1 200 OK\r\n')
            time.sleep(0.2)
            try:
                connection.sendall(b'Content-Length: 0\r\n\r\n')
            except OSError:
                pass
            return data

        with LocalServer(slow) as server:
            with self.assertRaises(RequestFailure) as raised:
                Transport(app.negotiate).request(
                    f'127.0.0.1:{server.port}', 'http', 'http://example.com/', 60
                )
        self.assertEqual(raised.exception.reason, 'timeout')
        self.assertEqual(raised.exception.stage, 'resposta')

    def test_transport_preserves_connect_403_status_and_proxy_stage(self):
        response = b'HTTP/1.1 403 Forbidden\r\n\r\n'
        with LocalServer(lambda connection, index: (read_request(connection), connection.sendall(response))[0]) as server:
            with self.assertRaises(RequestFailure) as raised:
                Transport(app.negotiate).request(
                    f'127.0.0.1:{server.port}', 'http', 'https://example.com/', 2000
                )
        self.assertEqual(raised.exception.reason, 'http_403')
        self.assertEqual(raised.exception.stage, 'proxy')
        self.assertEqual(raised.exception.status, 403)

    def test_deadline_reader_works_with_recv_only_sockets(self):
        class RecvOnlySocket:
            def __init__(self, data):
                self.data = bytearray(data)
                self.timeout = None

            def settimeout(self, timeout):
                self.timeout = timeout

            def recv(self, count):
                result = bytes(self.data[:count])
                del self.data[:count]
                return result

        buffer = bytearray(4)
        reader = DeadlineReader(RecvOnlySocket(b'abc'), time.monotonic() + 1)
        self.assertEqual(reader.readinto(buffer), 3)
        self.assertEqual(bytes(buffer), b'abc\x00')
        self.assertIsNotNone(reader.sock.timeout)


class NegotiateTests(unittest.TestCase):
    def test_http_connect_reports_auth_forbidden_and_malformed_replies(self):
        deadline = time.monotonic() + 2
        for reply, reason, status in (
            (b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n', 'autenticacao', 407),
            (b'HTTP/1.1 403 Forbidden\r\n\r\n', 'http_403', 403),
            (b'garbage\r\n\r\n', 'resposta_invalida', None),
        ):
            with self.subTest(reply=reply):
                with self.assertRaises(RequestFailure) as raised:
                    app.negotiate(FakeSocket(reply), 'http', 'example.com', None, deadline)
                self.assertEqual(raised.exception.reason, reason)
                self.assertEqual(raised.exception.stage, 'proxy')
                self.assertEqual(raised.exception.status, status)
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'A' * 17000), 'http', 'example.com', None, deadline)
        self.assertEqual(raised.exception.reason, 'resposta_invalida')

    def test_http_connect_brackets_ipv6_and_sends_basic_auth(self):
        sock = FakeSocket(b'HTTP/1.1 200 OK\r\n\r\n')
        app.negotiate(sock, 'http', '2606:4700:4700::1111', None, time.monotonic() + 2, 'user', 'pass')
        self.assertIn(b'CONNECT [2606:4700:4700::1111]:443 HTTP/1.1\r\n', sock.sent)
        self.assertIn(b'Host: [2606:4700:4700::1111]:443\r\n', sock.sent)
        self.assertIn(b'Proxy-Authorization: Basic ', sock.sent)

    def test_socks4_rejects_password_resolves_ipv4_and_validates_reply(self):
        deadline = time.monotonic() + 2
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b''), 'socks4', 'example.com', None, deadline, 'user', 'pass')
        self.assertEqual(raised.exception.reason, 'autenticacao')
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 443))]
        sock = FakeSocket(b'\x00\x5a' + b'\x00' * 6)
        with patch.object(app.socket, 'getaddrinfo', return_value=answers) as lookup:
            app.negotiate(sock, 'socks4', 'example.com', None, deadline)
        lookup.assert_called_once_with('example.com', 443, socket.AF_INET, socket.SOCK_STREAM)
        self.assertEqual(bytes(sock.sent), b'\x04\x01\x01\xbb\x01\x01\x01\x01\x00')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b''), 'socks4', '2606:4700:4700::1111', None, deadline)
        self.assertEqual(raised.exception.reason, 'destino_invalido')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b''), 'socks4', 'example.com', 'not-an-ip', deadline)
        self.assertEqual(raised.exception.reason, 'destino_invalido')
        with self.assertRaises(ConnectionError) as raised:
            app.negotiate(FakeSocket(b'\x00\x5b' + b'\x00' * 6), 'socks4', 'example.com', '1.1.1.1', deadline)
        self.assertEqual(raised.exception.reason, 'negociacao_proxy')

    def test_socks5_ipv6_target_auth_errors_and_malformed_replies(self):
        deadline = time.monotonic() + 2
        target = '2606:4700:4700::1111'
        sock = FakeSocket(b'\x05\x00' + b'\x05\x00\x00\x01' + b'\x00' * 6)
        app.negotiate(sock, 'socks5', target, None, deadline)
        expected = b'\x05\x01\x00\x04' + socket.inet_pton(socket.AF_INET6, target) + struct.pack('!H', 443)
        self.assertEqual(bytes(sock.sent), b'\x05\x01\x00' + expected)
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x05\x02\x01\x01'), 'socks5', 'example.com', None, deadline, 'user', 'wrong')
        self.assertEqual(raised.exception.reason, 'autenticacao')
        denied = FakeSocket(b'\x05\x02' + b'\x01\x01')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(denied, 'socks5', 'example.com', None, deadline, 'user', 'wrong')
        self.assertEqual(raised.exception.reason, 'autenticacao')
        self.assertTrue(bytes(denied.sent).startswith(b'\x05\x02\x00\x02\x01\x04user\x05wrong'))
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x04\x00'), 'socks5', 'example.com', None, deadline)
        self.assertEqual(raised.exception.reason, 'resposta_invalida')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x05\x02'), 'socks5', 'example.com', None, deadline)
        self.assertEqual(raised.exception.reason, 'autenticacao')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x05\x00' + b'\x05\x02\x00\x01'), 'socks5', 'example.com', None, deadline)
        self.assertEqual(raised.exception.reason, 'negociacao_proxy')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x05\x00' + b'\x05\x00\x00\x09'), 'socks5', 'example.com', None, deadline)
        self.assertEqual(raised.exception.reason, 'resposta_invalida')
        with self.assertRaises(RequestFailure) as raised:
            app.negotiate(FakeSocket(b'\x05\x00'), 'socks5', '.'.join(['a' * 60] * 5), None, deadline)
        self.assertEqual(raised.exception.reason, 'destino_invalido')


class ValidatorAndConfirmTests(unittest.TestCase):
    def test_validator_prepare_collects_direct_ips_and_explains_failure(self):
        validator = Validator.prepare(FakeTransport(), target='https://example.com/', expected_text='esperada')
        self.assertEqual(validator.direct_ips, {'8.8.8.8'})

        class Failing(FakeTransport):
            def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
                raise RequestFailure('timeout', 'tcp')

        with self.assertRaises(ValueError) as raised:
            Validator.prepare(Failing())
        message = str(raised.exception)
        self.assertIn('verificação da conexão direta falhou em www.cloudflare.com', message)
        self.assertIn('timeout', message)
        self.assertIn('nenhum candidato foi testado', message)

    def test_validator_reports_exit_phase_and_target_phase_stages(self):
        class TargetFail(FakeTransport):
            def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
                if 'example.com' in url:
                    raise RequestFailure('timeout', 'tcp')
                return super().request(candidate, protocol, url, max_ms, body_limit)

        result = Validator(TargetFail(), {'1.1.1.1'}, target='https://example.com/')('8.8.8.8:80', 'http', 170)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'timeout')
        self.assertEqual(result.stage, 'alvo/tcp')
        self.assertEqual(result.exit_ip, '8.8.8.8')
        self.assertIsNone(result.target_status)
        self.assertEqual(result.identity_services, ['www.cloudflare.com'])

        class ExitFail(FakeTransport):
            def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
                raise RequestFailure('timeout', 'tcp')

        result = Validator(ExitFail(), {'1.1.1.1'})('8.8.8.8:80', 'http', 170)
        self.assertEqual(result.error, 'timeout')
        self.assertEqual(result.stage, 'ip_saida/tcp')
        self.assertIsNone(result.exit_ip)

    def test_validator_content_flag_and_http_2xx_requirement(self):
        result = Validator(FakeTransport(), {'1.1.1.1'}, target='https://example.com/')('8.8.8.8:80', 'http', 170)
        self.assertTrue(result.ok)
        self.assertEqual(result.target_status, 200)
        self.assertFalse(result.content_verified)
        verified = Validator(FakeTransport(), {'1.1.1.1'}, target='https://example.com/', expected_text='esperada')('8.8.8.8:80', 'http', 170)
        self.assertTrue(verified.content_verified)

    def test_confirm_candidate_statistics_and_identity_union(self):
        results = iter([
            ValidationResult(True, 10, '8.8.8.8', identity_services=['a']),
            ValidationResult(True, 20, '8.8.8.8', identity_services=['b']),
        ])
        result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: next(results), 2)
        self.assertTrue(result.ok)
        self.assertEqual(result.latency_ms, 20)
        self.assertEqual(result.samples_ms, [10, 20])
        self.assertEqual(result.median_ms, 15)
        self.assertEqual(result.jitter_ms, 10)
        self.assertEqual(result.identity_services, ['a', 'b'])
        self.assertEqual(app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: 20, 2), 20)

    def test_confirm_candidate_rejects_invalid_latency_exits_and_confirmations(self):
        cases = [
            (lambda *args: None, None, None),
            (lambda *args: True, None, None),
            (lambda *args: 'slow', None, None),
            (lambda *args: ValidationResult(True, None, '8.8.8.8'), 'latencia_excedida', None),
            (lambda *args: ValidationResult(True, 500, '8.8.8.8'), 'latencia_excedida', None),
            (lambda *args: ValidationResult(True, 'slow', '8.8.8.8'), 'latencia_invalida', 'teste'),
            (lambda *args: ValidationResult(True, 10, ''), 'ip_saida_invalido', 'ip_saida'),
        ]
        for tester, error, stage in cases:
            with self.subTest(result=error):
                result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, tester, 2)
                if error is None:
                    self.assertIsNone(result)
                else:
                    self.assertFalse(result.ok)
                    self.assertEqual(result.error, error)
                    self.assertEqual(result.stage, stage)
        with self.assertRaises(ValueError):
            app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: 10, 0)
        result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: (_ for _ in ()).throw(RuntimeError('boom')), 2)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'falha_temporaria')
        self.assertEqual(result.stage, 'teste')

    def test_confirm_candidate_keeps_partial_samples_after_a_failed_confirmation(self):
        results = iter([
            ValidationResult(True, 10, '8.8.8.8'),
            ValidationResult(False, error='timeout', stage='tcp'),
        ])
        result = app.confirm_candidate('8.8.8.8:80', 'http', 170, None, lambda *args: next(results), 2)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, 'timeout')
        self.assertEqual(result.samples_ms, [10])


class BatchTests(unittest.TestCase):
    def test_test_batch_handles_empty_candidates_and_reports_progress(self):
        called = []
        with redirect_stdout(io.StringIO()):
            app.test_batch([], 'http', 170, 1, 2, set(), io.StringIO(), lambda *args: None,
                           on_approved=lambda *args: called.append(args),
                           on_tested=lambda *args: called.append(args),
                           on_result=lambda *args: called.append(args))
        self.assertEqual(called, [])
        results = []
        candidates = [f'10.0.0.{index}:80' for index in range(100)]
        with redirect_stdout(io.StringIO()) as output:
            app.test_batch(candidates, 'http', 170, 1, 4, set(), io.StringIO(), lambda *args: None,
                           on_result=lambda candidate, result, selected: results.append((candidate, selected)))
        self.assertEqual(len(results), 100)
        self.assertIn('[teste] 100 testados nesta rodada | 0/1 aprovados', output.getvalue())
        with self.assertRaises(ValueError):
            app.test_batch([], 'http', 170, 1, 0, set(), io.StringIO(), lambda *args: None)

    def test_test_batch_isolates_a_tester_exception_and_keeps_approvals(self):
        def tester(candidate, *args):
            if candidate.startswith('bad'):
                raise RuntimeError('boom')
            return ValidationResult(True, 20.0, '8.8.8.8')

        recorded = {}
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            app.test_batch(['bad:80', 'good:80'], 'http', 170, 1, 1, set(), stream, tester,
                           on_result=lambda candidate, result, selected: recorded.setdefault(candidate, result))
        self.assertEqual(stream.getvalue(), 'good:80\n')
        self.assertFalse(recorded['bad:80'].ok)
        self.assertEqual(recorded['bad:80'].error, 'falha_temporaria')
        self.assertEqual(recorded['bad:80'].stage, 'teste')
        self.assertTrue(recorded['good:80'].ok)

    def test_test_batch_skips_work_when_goal_is_already_saved(self):
        calls = []
        stream = io.StringIO()
        app.test_batch(['9.9.9.9:80'], 'http', 170, 1, 2, {'8.8.8.8:80'}, stream, lambda *args: calls.append(args))
        self.assertEqual(calls, [])
        self.assertEqual(stream.getvalue(), '')

    def test_test_batch_keeps_partial_results_when_interrupted(self):
        def tester(candidate, *args):
            if candidate.startswith('stop'):
                raise KeyboardInterrupt()
            return ValidationResult(True, 10.0, '8.8.8.8')

        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                app.test_batch(['good:80', 'stop:80'], 'http', 170, 5, 1, set(), stream, tester)
        self.assertEqual(stream.getvalue(), 'good:80\n')


class CandidateAndCliTests(unittest.TestCase):
    def test_parse_candidates_ignores_bom_and_loose_parser_keeps_tolerances(self):
        self.assertEqual(app.parse_candidates('\ufeff8.8.8.8:80\n', 'http'), ['8.8.8.8:80'])
        text = '\ufeff8.8.8.8:8080:BR\n1.1.1.1:70000\nhttp://9.9.9.9:3128 | US\ninvalid\n'
        self.assertEqual(app.parse_candidates_loose(text, 'http'), ['8.8.8.8:8080', '9.9.9.9:3128'])

    def test_build_candidates_deduplicates_origins_across_rounds(self):
        origins = {}
        for _ in range(2):
            candidates, counts = app.build_candidates('http', 'historico', history=['8.8.8.8:80'], origins=origins)
        self.assertEqual(candidates, ['8.8.8.8:80'])
        self.assertEqual(counts['histórico'], 1)
        self.assertEqual(origins['8.8.8.8:80'], ['histórico'])
        with patch.object(app, 'collect', return_value=['8.8.8.8:80']):
            origins = {}
            candidates, _ = app.build_candidates('http', 'listas', origins=origins)
        self.assertEqual(candidates, ['8.8.8.8:80'])
        self.assertEqual(origins['8.8.8.8:80'], ['listas'])

    def test_cli_argument_types_report_portuguese_errors(self):
        cases = [
            (app.positive, 'abc', 'inteiro'),
            (app.positive, '0', 'inteiro'),
            (app.nonnegative, '-1', 'inteiro'),
            (app.connection_limit, '9999', 'máximo'),
            (app.source_url, 'ftp://example.com/', 'URL'),
            (app.source_url, 'http://example.com:99999/', 'URL'),
            (app.target_url, 'http://user:pass@example.com/', 'credenciais'),
            (app.target_url, 'http://example.com:99999/', 'porta'),
        ]
        for function, value, expected in cases:
            with self.subTest(function=function.__name__, value=value):
                with self.assertRaises(argparse.ArgumentTypeError) as raised:
                    function(value)
                self.assertIn(expected, str(raised.exception))
        self.assertEqual(app.source_url('  https://example.com/list.txt  '), 'https://example.com/list.txt')
        self.assertEqual(app.target_url(' https://example.com/path '), 'https://example.com/path')

    def test_main_rejects_empty_required_text_before_any_network(self):
        command = ['gerador_proxy.py', '--protocolo', 'http', '--alvo', 'https://example.com/', '--contem', '']
        with patch.object(sys, 'argv', command), redirect_stderr(io.StringIO()) as error, redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                app.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn('--contem', error.getvalue())

    def test_main_reports_direct_connection_failure_without_creating_output(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            output = folder / 'out.txt'
            state = folder / 'state.sqlite3'
            command = [
                'gerador_proxy.py', '--protocolo', 'http', '--latencia', '170', '--quantidade', '1',
                '--estado', str(state), '--sem-historico', '--saida', str(output), '--modo', 'listas',
            ]
            with patch.object(sys, 'argv', command), patch.object(app, 'Validator') as factory:
                factory.prepare.side_effect = ValueError('verificação da conexão direta falhou')
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(app.main(), 1)
            self.assertIn('erro: verificação da conexão direta falhou', error.getvalue())
            self.assertFalse(output.exists())

    def test_main_still_tests_socks4_candidates_when_local_dns_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            output = folder / 'out.txt'
            state = folder / 'state.sqlite3'
            calls = []
            def approve(candidates, protocol, max_ms, goal, workers, saved, stream, **kwargs):
                calls.append((candidates, kwargs.get('target_ip')))
                saved.add(candidates[0])
                stream.write(candidates[0] + '\n')
            command = [
                'gerador_proxy.py', '--protocolo', 'socks4', '--latencia', '170', '--quantidade', '1',
                '--estado', str(state), '--sem-historico', '--saida', str(output),
                '--modo', 'listas', '--uma-rodada',
            ]
            with patch.object(sys, 'argv', command), \
                    patch.object(app, 'build_candidates', return_value=(['8.8.8.8:1080'], {'listas': 1})), \
                    patch.object(app, 'test_batch', side_effect=approve), \
                    patch.object(app, 'make_validator') as factory, \
                    patch.object(app.socket, 'gethostbyname', side_effect=socket.gaierror('dns down')):
                factory.return_value.direct_ips = {'1.1.1.1'}
                with redirect_stdout(io.StringIO()) as stdout:
                    code = app.main()
            self.assertEqual(code, 0)
            self.assertEqual(calls, [(['8.8.8.8:1080'], None)])
            self.assertEqual(output.read_text().splitlines(), ['8.8.8.8:1080'])
            self.assertIn('[DNS indisponível]', stdout.getvalue())


if __name__ == '__main__':
    unittest.main()
