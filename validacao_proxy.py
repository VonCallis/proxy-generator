"""Tráfego real pelo proxy, identificação de saída e validação do destino."""

import base64
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import http.client
import io
import ipaddress
import json
import socket
import ssl
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

from fontes_proxy import endpoint


IDENTITY_URLS = ('https://www.cloudflare.com/cdn-cgi/trace', 'https://api.ipify.org?format=json')
PREPARE_TIMEOUT_MS = 15000


class RequestFailure(ConnectionError):
    def __init__(self, reason, stage, status=None):
        self.reason = reason
        self.stage = stage
        self.status = status
        super().__init__(f'{stage}: {reason}')


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes
    latency_ms: float
    url: str


@dataclass
class ValidationResult:
    ok: bool
    latency_ms: float | None = None
    exit_ip: str | None = None
    error: str | None = None
    stage: str | None = None
    target_status: int | None = None
    target_url: str | None = None
    identity_services: list = field(default_factory=list)
    samples_ms: list = field(default_factory=list)
    median_ms: float | None = None
    jitter_ms: float | None = None
    content_verified: bool = False
    checked_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def validate_url(value):
    if not isinstance(value, str):
        raise ValueError('informe uma URL HTTP/HTTPS')
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError('URL inválida')
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ValueError('URL inválida') from exc
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None:
        raise ValueError('informe uma URL HTTP/HTTPS sem credenciais embutidas')
    if any(character.isspace() for character in parsed.hostname):
        raise ValueError('host inválido na URL')
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError('porta de destino inválida') from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError('porta de destino inválida')
    try:
        parsed.hostname.encode('idna')
    except UnicodeError as exc:
        raise ValueError('host inválido na URL') from exc
    return value


def ascii_host(parsed):
    """Normaliza o hostname da URL para ASCII (IDNA), rejeitando hosts inválidos."""
    host = parsed.hostname
    if not host:
        raise ValueError('URL sem host')
    if any(character.isspace() for character in host):
        raise ValueError('host inválido na URL')
    try:
        return host.encode('idna').decode('ascii')
    except UnicodeError as exc:
        raise ValueError('host inválido na URL') from exc


def is_ipv6_literal(host):
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return False
    return True


def set_deadline(sock, deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('tempo total excedido')
    sock.settimeout(seconds)


class DeadlineReader(io.RawIOBase):
    def __init__(self, sock, deadline):
        super().__init__()
        self.sock = sock
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        set_deadline(self.sock, self.deadline)
        recv_into = getattr(self.sock, 'recv_into', None)
        if recv_into is None:
            data = self.sock.recv(len(buffer))
            buffer[:len(data)] = data
            return len(data)
        return recv_into(buffer)


class ResponseSocket:
    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline

    def makefile(self, *args, **kwargs):
        return io.BufferedReader(DeadlineReader(self.sock, self.deadline))


class Transport:
    def __init__(self, negotiate, tls_context=None):
        self.negotiate = negotiate
        self.tls = tls_context or ssl.create_default_context()

    def request(self, candidate, protocol, url, max_ms, body_limit=2097152):
        validate_url(url)
        started = time.monotonic()
        deadline = started + max_ms / 1000
        stage = 'tcp'
        item = None
        if candidate:
            try:
                item = endpoint(candidate, protocol)
            except (TypeError, ValueError) as exc:
                raise RequestFailure('endpoint_invalido', 'tcp') from exc
        try:
            for redirect in range(6):
                parsed = urlsplit(url)
                try:
                    host = ascii_host(parsed)
                except ValueError as exc:
                    raise RequestFailure('url_invalida', 'tcp') from exc
                port = parsed.port or (443 if parsed.scheme == 'https' else 80)
                connect_host = item.host if item else host
                connect_port = item.port if item else port
                seconds = deadline - time.monotonic()
                if seconds <= 0:
                    raise TimeoutError()
                stage = 'tcp'
                forward_http = item is not None and protocol == 'http' and parsed.scheme == 'http'
                with socket.create_connection((connect_host, connect_port), timeout=seconds) as raw:
                    secure = None
                    try:
                        if item and not forward_http:
                            stage = 'proxy'
                            ipv4 = None
                            if protocol == 'socks4':
                                if is_ipv6_literal(host):
                                    raise RequestFailure('destino_invalido', stage)
                                answers = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
                                if not answers:
                                    raise RequestFailure('destino_invalido', stage)
                                ipv4 = answers[0][4][0]
                            self.negotiate(raw, protocol, host, ipv4, deadline, item.username, item.password, destination_port=port)
                        connection = raw
                        if parsed.scheme == 'https':
                            stage = 'tls'
                            set_deadline(raw, deadline)
                            secure = self.tls.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
                            connection = secure
                            set_deadline(secure, deadline)
                            secure.do_handshake()
                        stage = 'resposta'
                        path = quote(parsed.path or '/', safe="/%:@!$&'()*+,;=-._~")
                        if parsed.query:
                            path += '?' + quote(parsed.query, safe="=&%/:?@!$'()*+,;~-._")
                        authority = f'[{host}]' if ':' in host else host
                        if parsed.port is not None:
                            authority += f':{port}'
                        request_path = f'http://{authority}{path}' if forward_http else path
                        auth = ''
                        if forward_http and item.username is not None:
                            token = base64.b64encode(f'{item.username}:{item.password or ""}'.encode()).decode('ascii')
                            auth = f'Proxy-Authorization: Basic {token}\r\n'
                        request = f'GET {request_path} HTTP/1.1\r\nHost: {authority}\r\nUser-Agent: ProxyValidator/3.0\r\nAccept: */*\r\nAccept-Encoding: identity\r\nConnection: close\r\n{auth}\r\n'
                        set_deadline(connection, deadline)
                        connection.sendall(request.encode('ascii'))
                        response = http.client.HTTPResponse(ResponseSocket(connection, deadline))
                        try:
                            response.begin()
                            headers = {name.lower(): value for name, value in response.getheaders()}
                            status = response.status
                            if item is not None and forward_http and status == 407:
                                raise RequestFailure('autenticacao', stage, 407)
                            if status in (301, 302, 303, 307, 308) and headers.get('location'):
                                if redirect == 5:
                                    raise RequestFailure('redirecionamentos_excedidos', stage, status)
                                try:
                                    url = validate_url(urljoin(url, headers['location']))
                                except ValueError as exc:
                                    raise RequestFailure('redirecionamento_invalido', stage, status) from exc
                                continue
                            expected = response.length
                            if expected is not None and expected > body_limit:
                                raise RequestFailure('corpo_excedido', stage, status)
                            body = bytearray()
                            while len(body) <= body_limit:
                                chunk = response.read1(min(65536, body_limit + 1 - len(body)))
                                if not chunk:
                                    break
                                body.extend(chunk)
                            if len(body) > body_limit:
                                raise RequestFailure('corpo_excedido', stage, status)
                            if expected is not None and len(body) != expected:
                                raise RequestFailure('resposta_incompleta', stage, status)
                            elapsed = (time.monotonic() - started) * 1000
                            if elapsed > max_ms:
                                raise TimeoutError()
                            return Reply(status, headers, bytes(body), elapsed, url)
                        finally:
                            response.close()
                    finally:
                        if secure is not None:
                            secure.close()
        except RequestFailure:
            raise
        except ssl.SSLCertVerificationError as exc:
            raise RequestFailure('certificado_invalido', stage) from exc
        except TimeoutError as exc:
            raise RequestFailure('timeout', stage) from exc
        except ConnectionRefusedError as exc:
            raise RequestFailure('conexao_recusada', stage) from exc
        except ssl.SSLError as exc:
            text = str(exc).lower()
            reason = 'timeout' if 'timed out' in text or 'timeout' in text else 'erro_tls'
            raise RequestFailure(reason, stage) from exc
        except http.client.IncompleteRead as exc:
            raise RequestFailure('resposta_incompleta', stage) from exc
        except (http.client.HTTPException, ValueError) as exc:
            raise RequestFailure('resposta_invalida', stage) from exc
        except OSError as exc:
            text = str(exc).lower()
            auth = any(word in text for word in ('autentica', 'usuário', 'senha', 'authentic', 'credential'))
            reason = 'autenticacao' if auth else ('negociacao_proxy' if stage == 'proxy' else 'erro_rede')
            raise RequestFailure(reason, stage) from exc


def identity(reply, url):
    if reply.status != 200:
        raise RequestFailure(f'http_{reply.status}', 'ip_saida', reply.status)
    try:
        if 'ipify.org' in url:
            payload = json.loads(reply.body)
            if not isinstance(payload, dict):
                raise ValueError('resposta de origem inesperada')
            value = payload['ip']
        else:
            fields = {}
            for line in reply.body.decode('utf-8').splitlines():
                if '=' in line:
                    key, _, item = line.partition('=')
                    fields[key] = item
            if fields.get('h') != 'www.cloudflare.com':
                raise ValueError('resposta de origem inesperada')
            value = fields['ip']
        if not isinstance(value, str):
            raise ValueError('ip de saída inválido')
        address = ipaddress.ip_address(value.strip())
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise ValueError('saída não pública')
        return str(address)
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise RequestFailure('ip_saida_invalido', 'ip_saida') from exc


class Validator:
    def __init__(self, transport, direct_ips, target=None, expected_text=None, body_limit=2097152):
        self.transport = transport
        self.direct_ips = set(direct_ips)
        self.target = validate_url(target) if target else None
        self.expected_text = expected_text
        self.body_limit = body_limit
        self.attempts = Counter()
        self.lock = threading.Lock()

    @classmethod
    def prepare(cls, transport, **kwargs):
        direct_ips = set()
        for url in IDENTITY_URLS:
            try:
                direct_ips.add(identity(transport.request(None, 'http', url, PREPARE_TIMEOUT_MS, 65536), url))
            except RequestFailure as exc:
                raise ValueError(f'verificação da conexão direta falhou em {urlsplit(url).hostname}: {exc.reason}; nenhum candidato foi testado') from exc
        return cls(transport, direct_ips, **kwargs)

    def __call__(self, candidate, protocol, max_ms, target_ip=None):
        with self.lock:
            attempt = self.attempts[candidate]
            self.attempts[candidate] += 1
        url = IDENTITY_URLS[attempt % len(IDENTITY_URLS)]
        service = urlsplit(url).hostname
        exit_ip = None
        target_status = None
        phase = 'ip_saida'
        try:
            reply = self.transport.request(candidate, protocol, url, max_ms, 65536)
            observed_ip = identity(reply, url)
            if observed_ip in self.direct_ips:
                # A reprovação vai para o diagnóstico. Não propague o IP direto.
                raise RequestFailure('mesma_saida', 'ip_saida')
            exit_ip = observed_ip
            latency = reply.latency_ms
            if self.target:
                phase = 'alvo'
                reply = self.transport.request(candidate, protocol, self.target, max_ms, self.body_limit)
                target_status = reply.status
                if not 200 <= reply.status < 300:
                    raise RequestFailure(f'http_{reply.status}', 'alvo', reply.status)
                if reply.headers.get('cf-mitigated', '').lower() == 'challenge':
                    raise RequestFailure('desafio_do_site', 'alvo', reply.status)
                if self.expected_text is not None and self.expected_text not in reply.body.decode('utf-8', errors='replace'):
                    raise RequestFailure('conteudo_inesperado', 'alvo', reply.status)
                latency = reply.latency_ms
            return ValidationResult(True, latency, exit_ip, target_status=target_status, target_url=self.target, identity_services=[service], content_verified=self.expected_text is not None)
        except RequestFailure as exc:
            stage = exc.stage if exc.stage in ('ip_saida', 'alvo') else f'{phase}/{exc.stage}'
            return ValidationResult(False, exit_ip=exit_ip, error=exc.reason, stage=stage, target_status=target_status, target_url=self.target, identity_services=[service])
