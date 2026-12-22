"""Combina fontes de proxies; salva somente proxies validados."""

import argparse
import base64
import hashlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from dataclasses import replace
import http.client
import ipaddress
import json
from itertools import zip_longest
from math import gcd
from pathlib import Path
import re
import socket
import ssl
import sqlite3
import struct
from statistics import median
import sys
import time
import urllib.request
from urllib.parse import urlsplit

import fontes_proxy as sources
from estado_proxy import SourceState
import sites_proxy
from validacao_proxy import (
    RequestFailure,
    ResponseSocket,
    Transport,
    ValidationResult,
    Validator,
    is_ipv6_literal,
    validate_url,
)
from relatorio_proxy import ReportBundle


SOURCES = (
    # This source publishes fastest-first results. Preserve that order locally.
    'https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/{protocol}.txt',
    'https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/{protocol}/data.txt',
    'https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/{protocol}.txt',
    'https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/{protocol}.txt',
    'https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-{protocol}.txt',
    'https://raw.githubusercontent.com/mmpx12/proxy-list/master/{protocol}.txt',
    'https://raw.githubusercontent.com/vakhov/fresh-proxy-list/master/{protocol}.txt',
    # hideip.me publica "ip:porta:Pais"; o parser tolerante extrai o par ip:porta.
    'https://raw.githubusercontent.com/zloi-user/hideip.me/main/{protocol}.txt',
)
# Feeds com nome proprio por protocolo ou de protocolo unico. Passam pelo mesmo
# validador real, entao um feed morto ou com rotulo errado custa so tempo de teste.
PROTOCOL_SOURCES = {
    'http': (
        'https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt',
        'https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt',
        'https://raw.githubusercontent.com/sunny9577/proxy-scraper/master/proxies.txt',
    ),
    'socks4': (
        'https://raw.githubusercontent.com/roosterkid/openproxylist/main/SOCKS4_RAW.txt',
    ),
    'socks5': (
        'https://raw.githubusercontent.com/roosterkid/openproxylist/main/SOCKS5_RAW.txt',
        'https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt',
    ),
}
TARGET_HOST = 'www.cloudflare.com'
TARGET_PATH = '/cdn-cgi/trace'
REFRESH_SECONDS = 60
MAX_WORKERS = 200
TLS_CONTEXT = ssl.create_default_context()
def public_address(address):
    return address.is_global and not address.is_multicast and not address.is_reserved


def parse_candidates(text, protocol):
    if text.startswith('\ufeff'):
        text = text[1:]
    candidates = {}
    for line in text.splitlines():
        try:
            item = sources.endpoint(line, protocol)
            if sources.public_ipv4(item.host):
                candidates[item.render()] = None
        except ValueError:
            continue
    return list(candidates)


ADDRESS_PATTERN = re.compile(r'(?<![\d.])((?:\d{1,3}\.){3}\d{1,3}):(\d{1,5})(?![\d.])')


def parse_candidates_loose(text, protocol):
    """Tolerant line parser for public feeds: keeps scheme/credentials when present,
    and otherwise extracts the first IP:PORT in the line, ignoring trailing fields
    like ':País', table pipes or protocol labels. parse_candidates stays strict."""
    if text.startswith('\ufeff'):
        text = text[1:]
    candidates = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('#', '//')):
            continue
        if '://' in line:
            token = line.split()[0] if ' ' in line else line
            try:
                item = sources.endpoint(token, protocol)
                if sources.public_ipv4(item.host):
                    candidates[item.render()] = None
                    continue
            except ValueError:
                pass
        match = ADDRESS_PATTERN.search(line)
        if not match:
            continue
        host, port = match.group(1), int(match.group(2))
        if sources.public_ipv4(host) and 1 <= port <= 65535:
            candidates[f'{host}:{port}'] = None
    return list(candidates)


def download_source(url, protocol):
    request = urllib.request.Request(url, headers={'User-Agent': 'ProxyChecker/1.0'})
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read(8_000_001)
    if len(raw) > 8_000_000:
        raise ValueError('resposta da fonte excede 8 MB')
    return parse_candidates_loose(raw.decode('utf-8-sig', errors='replace'), protocol)


def collect(protocol):
    feeds = tuple(SOURCES) + tuple(PROTOCOL_SOURCES.get(protocol, ()))
    if not feeds:
        return []
    batches = [[] for _ in feeds]
    with ThreadPoolExecutor(max_workers=min(len(feeds), 16)) as pool:
        futures = {pool.submit(download_source, source.format(protocol=protocol), protocol): index for index, source in enumerate(feeds)}
        for future in as_completed(futures):
            try:
                batches[futures[future]] = future.result()
            except Exception as exc:
                print(f'[fonte indisponível] {feeds[futures[future]]}: {exc}')
    return list(dict.fromkeys(candidate for batch in batches for candidate in batch))


def merge_candidates(*groups):
    """Interleave inputs so local candidates do not wait behind lists."""
    seen = set()
    merged = []
    for row in zip_longest(*groups):
        for candidate in row:
            if candidate is not None and candidate not in seen:
                seen.add(candidate)
                merged.append(candidate)
    return merged


def build_candidates(protocol, mode, files=(), urls=(), *, history=(), apis=(), hosts=(), inventories=(), cache=None, force_refresh=False, websites=False, origins=None, expanded=False, refresh_seconds=300, countries='br'):
    groups = {}
    def daily(key, loader):
        return cache.cached(key, loader, ttl=refresh_seconds, force=force_refresh) if cache else loader()
    if websites and mode in ('misto', 'sites', 'completo'):
        options = {'origins': origins} if origins is not None else {}
        options.update(expand=expanded, refresh_seconds=refresh_seconds)
        if countries != 'br':
            options['countries'] = countries
        groups['sites BR' if countries == 'br' else 'sites globais'] = sites_proxy.collect_sites(protocol, cache, force_refresh, **options)
    if mode in ('misto', 'listas', 'completo'):
        groups['listas'] = daily(f'listas:{protocol}', lambda: collect(protocol))
        if urls:
            with ThreadPoolExecutor(max_workers=min(len(urls), 8)) as pool:
                futures = [pool.submit(daily, f'url:{url}:{protocol}', lambda url=url: download_source(url.replace('{protocol}', protocol), protocol)) for url in urls]
                batches = []
                for url, future in zip(urls, futures):
                    try:
                        batches.append(future.result())
                    except Exception as exc:
                        print(f'[fonte extra indisponível] {url}: {exc}')
            groups['URLs extras'] = merge_candidates(*batches)
    if mode in ('misto', 'arquivos'):
        groups['arquivos'] = merge_candidates(*(
            sources.resolve_entries(Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines(), protocol) for path in files
        ))
    if mode in ('misto', 'apis', 'completo'):
        identity = hashlib.sha256(json.dumps(apis, sort_keys=True).encode()).hexdigest()
        groups['APIs'] = daily(f'apis:{identity}:{protocol}', lambda: sources.collect_apis(apis, protocol)) if apis else []
    if mode in ('misto', 'dns'):
        groups['DNS'] = sources.resolve_entries(hosts, protocol)
    if mode in ('misto', 'infra'):
        groups['infra própria'] = sources.read_inventory(inventories, protocol)
    # Previously approved does not mean fresh. Reuse requires explicit history mode.
    preferred = list(history) if mode == 'historico' else []
    counts = {name: len(values) for name, values in groups.items()}
    counts['histórico'] = len(preferred)
    if origins is not None:
        for name, values in groups.items():
            for candidate in values:
                names = origins.setdefault(candidate, [])
                if name not in ('sites BR', 'sites globais') and name not in names:
                    names.append(name)
        for candidate in preferred:
            names = origins.setdefault(candidate, [])
            if 'histórico' not in names:
                names.append('histórico')
    candidates = list(dict.fromkeys(preferred + merge_candidates(*groups.values())))
    return candidates, counts


def remaining(sock, deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('limite de latência excedido')
    sock.settimeout(seconds)


def recv_exact(sock, count, deadline):
    result = bytearray()
    while len(result) < count:
        remaining(sock, deadline)
        part = sock.recv(count - len(result))
        if not part:
            raise ConnectionError('proxy encerrou a conexão')
        result.extend(part)
    return bytes(result)


def send(sock, data, deadline):
    remaining(sock, deadline)
    sock.sendall(data)


def authority(host, port, include_port=True):
    """Monta host:porta com colchetes para IPv6 literal."""
    literal = f'[{host}]' if ':' in host else host
    return f'{literal}:{port}' if include_port else literal


def negotiate(sock, protocol, host, ipv4, deadline, username=None, password=None, destination_port=443):
    port = struct.pack('!H', destination_port)
    if protocol == 'http':
        authentication = ''
        if username is not None:
            token = base64.b64encode(f'{username}:{password or ""}'.encode('utf-8')).decode('ascii')
            authentication = f'Proxy-Authorization: Basic {token}\r\n'
        target = authority(host, destination_port)
        send(sock, f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{authentication}\r\n'.encode('ascii'), deadline)
        header = bytearray()
        while not header.endswith(b'\r\n\r\n'):
            if len(header) >= 16384:
                raise RequestFailure('resposta_invalida', 'proxy')
            header.extend(recv_exact(sock, 1, deadline))
        status = header.split(b'\r\n', 1)[0].split()
        if len(status) < 2 or not status[0].startswith(b'HTTP/') or not status[1].isdigit():
            raise RequestFailure('resposta_invalida', 'proxy')
        code = int(status[1])
        if code == 407:
            raise RequestFailure('autenticacao', 'proxy', 407)
        if code != 200:
            raise RequestFailure(f'http_{code}', 'proxy', code)
    elif protocol == 'socks4':
        if password is not None:
            raise RequestFailure('autenticacao', 'proxy')
        if ipv4 is None:
            if is_ipv6_literal(host):
                raise RequestFailure('destino_invalido', 'proxy')
            try:
                answers = socket.getaddrinfo(host, destination_port, socket.AF_INET, socket.SOCK_STREAM)
            except OSError as exc:
                raise RequestFailure('negociacao_proxy', 'proxy') from exc
            if not answers:
                raise RequestFailure('destino_invalido', 'proxy')
            ipv4 = answers[0][4][0]
        try:
            packed = socket.inet_aton(ipv4)
        except (OSError, TypeError) as exc:
            raise RequestFailure('destino_invalido', 'proxy') from exc
        user_id = (username or '').encode('utf-8')
        send(sock, b'\x04\x01' + port + packed + user_id + b'\x00', deadline)
        reply = recv_exact(sock, 8, deadline)
        if reply[:2] != b'\x00\x5a':
            raise RequestFailure('negociacao_proxy', 'proxy')
    elif protocol == 'socks5':
        send(sock, b'\x05\x02\x00\x02' if username is not None else b'\x05\x01\x00', deadline)
        method = recv_exact(sock, 2, deadline)
        if method[:1] != b'\x05':
            raise RequestFailure('resposta_invalida', 'proxy')
        if method == b'\x05\x02' and username is not None:
            user = username.encode('utf-8')
            secret = (password or '').encode('utf-8')
            if not 1 <= len(user) <= 255 or not 1 <= len(secret) <= 255:
                raise RequestFailure('autenticacao', 'proxy')
            send(sock, b'\x01' + bytes([len(user)]) + user + bytes([len(secret)]) + secret, deadline)
            if recv_exact(sock, 2, deadline) != b'\x01\x00':
                raise RequestFailure('autenticacao', 'proxy')
        elif method != b'\x05\x00':
            raise RequestFailure('autenticacao', 'proxy')
        if is_ipv6_literal(host):
            address = b'\x04' + socket.inet_pton(socket.AF_INET6, host)
        else:
            try:
                domain = host.encode('idna')
            except UnicodeError as exc:
                raise RequestFailure('destino_invalido', 'proxy') from exc
            if not 1 <= len(domain) <= 255:
                raise RequestFailure('destino_invalido', 'proxy')
            address = b'\x03' + bytes([len(domain)]) + domain
        send(sock, b'\x05\x01\x00' + address + port, deadline)
        reply = recv_exact(sock, 4, deadline)
        if reply[0] != 5:
            raise RequestFailure('resposta_invalida', 'proxy')
        if reply[1] != 0:
            raise RequestFailure('negociacao_proxy', 'proxy')
        if reply[2] != 0:
            raise RequestFailure('resposta_invalida', 'proxy')
        if reply[3] == 1:
            length = 4
        elif reply[3] == 4:
            length = 16
        elif reply[3] == 3:
            length = recv_exact(sock, 1, deadline)[0]
            if length == 0:
                raise RequestFailure('resposta_invalida', 'proxy')
        else:
            raise RequestFailure('resposta_invalida', 'proxy')
        recv_exact(sock, length + 2, deadline)
    else:
        raise ValueError('protocolo inválido')


def probe(candidate, protocol, max_ms, target_ip):
    started = time.monotonic()
    deadline = started + max_ms / 1000
    try:
        item = sources.endpoint(candidate, protocol)
        with socket.create_connection((item.host, item.port), timeout=max_ms / 1000) as raw:
            negotiate(raw, protocol, TARGET_HOST, target_ip, deadline, item.username, item.password)
            remaining(raw, deadline)
            with TLS_CONTEXT.wrap_socket(raw, server_hostname=TARGET_HOST, do_handshake_on_connect=False) as secure:
                remaining(secure, deadline)
                secure.do_handshake()
                send(secure, f'GET {TARGET_PATH} HTTP/1.1\r\nHost: {TARGET_HOST}\r\nConnection: close\r\nAccept-Encoding: identity\r\n\r\n'.encode('ascii'), deadline)
                # CORPO chunked e cabeçalhos: cada leitura recalcula o prazo total.
                response = http.client.HTTPResponse(ResponseSocket(secure, deadline))
                try:
                    response.begin()
                    body = bytearray()
                    while len(body) < 16384:
                        chunk = response.read1(min(2048, 16384 - len(body)))
                        if not chunk:
                            break
                        body.extend(chunk)
                    elapsed = (time.monotonic() - started) * 1000
                    fields = dict(line.split('=', 1) for line in body.decode('utf-8', errors='replace').splitlines() if '=' in line)
                    address = ipaddress.ip_address(fields.get('ip', ''))
                    if response.status == 200 and fields.get('h') == TARGET_HOST and public_address(address) and elapsed <= max_ms:
                        return elapsed
                finally:
                    response.close()
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        pass
    return None


def confirm_candidate(candidate, protocol, max_ms, target_ip, tester, confirmations):
    if confirmations < 1:
        raise ValueError('confirmações deve ser pelo menos 1')
    latencies = []
    samples = []
    for _ in range(confirmations):
        try:
            result = tester(candidate, protocol, max_ms, target_ip)
        except Exception:
            return ValidationResult(False, error='falha_temporaria', stage='teste', samples_ms=latencies)
        if isinstance(result, ValidationResult):
            if not result.ok:
                return replace(result, samples_ms=latencies)
            if not result.exit_ip:
                return replace(result, ok=False, error='ip_saida_invalido', stage='ip_saida', samples_ms=latencies)
            if samples and result.exit_ip != samples[0].exit_ip:
                return replace(result, ok=False, error='saida_variavel', stage='ip_saida', samples_ms=latencies)
            samples.append(result)
            latency = result.latency_ms
        else:
            latency = result
        if latency is None:
            if isinstance(result, ValidationResult):
                return replace(result, ok=False, error='latencia_excedida', samples_ms=latencies)
            return None
        if isinstance(latency, bool) or not isinstance(latency, (int, float)):
            if isinstance(result, ValidationResult):
                return replace(result, ok=False, error='latencia_invalida', stage='teste', samples_ms=latencies)
            return None
        if not 0 <= latency <= max_ms:
            if isinstance(result, ValidationResult):
                return replace(result, ok=False, error='latencia_excedida', samples_ms=latencies)
            return None
        latencies.append(latency)
    if samples:
        services = list(dict.fromkeys(service for sample in samples for service in sample.identity_services))
        return replace(samples[-1], latency_ms=max(latencies), samples_ms=latencies, median_ms=median(latencies), jitter_ms=max(latencies)-min(latencies), identity_services=services)
    return max(latencies)


def test_batch(candidates, protocol, max_ms, goal, workers, saved, stream, tester=probe, target_ip=None, confirmations=2, on_approved=None, on_tested=None, on_result=None, seen_exits=None):
    if workers <= 0:
        raise ValueError('conexões simultâneas devem ser maiores que zero')
    iterator = iter(candidates)
    pool = ThreadPoolExecutor(max_workers=workers)
    pending = set()
    tested = 0

    def fill():
        while len(pending) < workers:
            candidate = next(iterator, None)
            if candidate is None:
                break
            future = pool.submit(confirm_candidate, candidate, protocol, max_ms, target_ip, tester, confirmations)
            future.candidate = candidate
            pending.add(future)

    def read(future):
        try:
            return future.result()
        except Exception:
            return ValidationResult(False, error='falha_temporaria', stage='teste')

    def latency_of(result):
        if isinstance(result, ValidationResult):
            return result.latency_ms if result.ok else None
        if isinstance(result, bool) or not isinstance(result, (int, float)):
            return None
        return result

    try:
        if len(saved) < goal:
            fill()
        while pending and len(saved) < goal:
            # wait() evita acumular um as_completed por resultado sobre os futuros pendentes.
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            remaining_done = list(done)
            while remaining_done:
                future = remaining_done.pop()
                if len(saved) >= goal:
                    pending.add(future)
                    continue
                result = read(future)
                candidate = future.candidate
                if isinstance(result, ValidationResult) and result.ok and seen_exits is not None and result.exit_ip in seen_exits:
                    result = replace(result, ok=False, error='saida_duplicada', stage='ip_saida')
                latency = latency_of(result)
                tested += 1
                if on_tested is not None:
                    on_tested(candidate, latency)
                selected = latency is not None and latency <= max_ms and candidate not in saved
                if selected:
                    stream.write(candidate + '\n')
                    stream.flush()
                    saved.add(candidate)
                    if seen_exits is not None and isinstance(result, ValidationResult):
                        seen_exits.add(result.exit_ip)
                    if on_approved is not None:
                        on_approved(candidate, latency)
                    exit_info = f' | saída {result.exit_ip}' if isinstance(result, ValidationResult) else ''
                    print(f'[aprovado {len(saved)}/{goal}] {protocol}://{candidate.rsplit("@", 1)[-1]} | {latency:.1f} ms{exit_info}')
                elif tested % 100 == 0:
                    print(f'[teste] {tested} testados nesta rodada | {len(saved)}/{goal} aprovados')
                if on_result is not None:
                    on_result(candidate, result, selected)
            if len(saved) < goal:
                fill()
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
        if on_tested is not None or on_result is not None:
            for future in pending:
                if future.cancelled():
                    continue
                result = read(future)
                latency = latency_of(result)
                if on_tested is not None:
                    on_tested(future.candidate, latency)
                if on_result is not None:
                    on_result(future.candidate, result, False)


def positive(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError('informe um número inteiro maior que zero') from exc
    if number <= 0:
        raise argparse.ArgumentTypeError('informe um número inteiro maior que zero')
    return number

def connection_limit(value):
    number = positive(value)
    if number > MAX_WORKERS:
        raise argparse.ArgumentTypeError(f'use no máximo {MAX_WORKERS} conexões')
    return number


def source_url(value):
    text = str(value).strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in text):
        raise argparse.ArgumentTypeError('a fonte deve ser uma URL HTTP ou HTTPS')
    try:
        parsed = urlsplit(text)
        parsed.port
        if parsed.hostname:
            if any(character.isspace() for character in parsed.hostname):
                raise ValueError('host inválido')
            parsed.hostname.encode('idna')
    except (UnicodeError, ValueError) as exc:
        raise argparse.ArgumentTypeError('a fonte deve ser uma URL HTTP ou HTTPS válida') from exc
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise argparse.ArgumentTypeError('a fonte deve ser uma URL HTTP ou HTTPS')
    return text


def target_url(value):
    try:
        return validate_url(str(value).strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def nonnegative(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError('informe zero ou um inteiro positivo') from exc
    if number < 0:
        raise argparse.ArgumentTypeError('informe zero ou um inteiro positivo')
    return number


def ask_number(label, default):
    while True:
        try:
            return positive(input(f'{label} [{default}]: ').strip() or str(default))
        except (ValueError, argparse.ArgumentTypeError):
            print('informe um número inteiro maior que zero.')


def make_validator(options):
    return Validator.prepare(Transport(negotiate, TLS_CONTEXT), target=options.alvo, expected_text=options.contem, body_limit=options.max_corpo)


def main():
    parser = argparse.ArgumentParser(
        description='Combina listas, arquivos e URLs; valida cada proxy com HTTPS real e salva somente os aprovados.',
        epilog='Ctrl+C interrompe a busca e mantém os aprovados já salvos. Saída: proxy://ip:porta por linha, além de relatórios JSON/CSV e diagnóstico JSONL.',
    )
    parser.add_argument('--protocolo', choices=('http', 'socks4', 'socks5'), help='protocolo a testar (padrão: pergunta ao iniciar)')
    parser.add_argument('--latencia', type=positive, help='limite da requisição HTTPS completa, em ms (padrão: pergunta ao iniciar: 170)')
    parser.add_argument('--quantidade', type=positive, help='quantidade exata de proxies únicos para salvar (padrão: pergunta ao iniciar: 10)')
    parser.add_argument('--conexoes', type=connection_limit, default=40, help=f'testes simultâneos (padrão: 40, máximo: {MAX_WORKERS})')
    parser.add_argument('--confirmacoes', type=positive, default=2, help='requisições aprovadas por proxy antes de salvar, mínimo 2 (padrão: 2)')
    parser.add_argument('--saida', type=Path, help='arquivo TXT de saída (um IP:PORTA por linha; não pode existir antes)')
    parser.add_argument('--modo', choices=('sites', 'completo', 'misto', 'listas', 'arquivos', 'apis', 'dns', 'historico', 'infra'), default='sites', help='origem dos candidatos (padrão: sites; completo = sites + listas + APIs, máximo volume)')
    parser.add_argument('--entrada', type=Path, action='append', default=[], help='arquivo de candidatos; pode repetir esta opção')
    parser.add_argument('--fonte', type=source_url, action='append', default=[], help='URL extra de lista TXT; aceita {protocol}; pode repetir')
    parser.add_argument('--config', type=Path, help='configuração JSON das fontes; usa fontes.json se existir')
    parser.add_argument('--api-url', type=source_url, action='append', default=[], help='API adicional TXT/JSON; aceita {protocol}; pode repetir')
    parser.add_argument('--host', action='append', default=[], help='endpoint de provedor por hostname, como socks5://servidor:1080')
    parser.add_argument('--infra-manifest', type=Path, action='append', default=[], help='endpoints.json de infraestrutura própria; pode repetir')
    parser.add_argument('--historico', type=Path, default=Path('historico_proxies.json'), help='histórico persistente dos aprovados')
    parser.add_argument('--sem-historico', action='store_true', help='desativa leitura e gravação do histórico')
    default_state = Path('D:/ProxyGerador/estado.sqlite3') if Path('D:/').is_dir() else Path('estado_proxy.sqlite3')
    parser.add_argument('--estado', type=Path, default=default_state, help='banco de fontes e histórico de tentativas')
    parser.add_argument('--atualizar-fontes', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--retentar-falhas-horas', type=positive, default=6, help='espera inicial para retestar falhas temporárias (padrão: 6h)')
    parser.add_argument('--retestar-horas', type=nonnegative, default=None, help='compatibilidade: ajusta só retestes de falhas; 0 desativa; aprovados continuam bloqueados')
    parser.add_argument('--paises', choices=('todos', 'br'), default='todos', help='todos inclui fontes globais; br restringe os sites ao Brasil')
    parser.add_argument('--busca', choices=('ampla', 'normal'), default='ampla', help='ampla também confirma protocolos em outros endpoints publicados')
    parser.add_argument('--atualizar-minutos', type=positive, default=5, help='intervalo de atualização enquanto o programa fica aberto (padrão: 5min)')
    parser.add_argument('--alvo', type=target_url, help='URL HTTP/HTTPS que os proxies precisam acessar além da verificação de saída')
    parser.add_argument('--contem', help='texto obrigatório na resposta do alvo; exige --alvo')
    parser.add_argument('--max-corpo', type=positive, default=2097152, help='tamanho máximo da resposta do alvo em bytes (padrão: 2 MiB)')
    parser.add_argument('--permitir-saida-repetida', action='store_true', help='permite endpoints diferentes com o mesmo IP de saída')
    parser.add_argument('--uma-rodada', action='store_true', help='encerra após testar os candidatos atuais, mesmo abaixo da meta')
    args = parser.parse_args()
    retry_hours = args.retentar_falhas_horas if args.retestar_horas is None else args.retestar_horas
    if args.contem is not None and not args.alvo:
        parser.error('--contem exige --alvo')
    if args.contem is not None and not args.contem.strip():
        parser.error('--contem exige um texto não vazio')
    if args.confirmacoes < 2:
        parser.error('use pelo menos 2 confirmações para verificar a saída em dois serviços')
    config_path = args.config or (Path('fontes.json') if Path('fontes.json').is_file() else None)
    try:
        config = sources.load_config(config_path)
        history = None if args.sem_historico else sources.ProxyHistory(args.historico)
    except (OSError, ValueError) as exc:
        parser.error(f'não foi possível carregar configuração/histórico: {exc}')
    apis = config.get('apis', list(sources.DEFAULT_APIS))
    apis = apis + [{'name': f'API extra {index}', 'url': url, 'format': 'auto'} for index, url in enumerate(args.api_url, 1)]
    hosts = config.get('hosts', []) + args.host
    config_folder = config_path.resolve().parent if config_path else Path.cwd()
    inventories = [config_folder / path for path in config.get('infra_manifests', [])] + args.infra_manifest
    files = args.entrada
    if not files and Path('candidatos.txt').is_file():
        files = [Path('candidatos.txt')]
    for path in files:
        if not path.is_file():
            parser.error(f'arquivo de candidatos não encontrado: {path}')
    if args.modo == 'arquivos' and not files:
        parser.error('o modo arquivos exige --entrada ou candidatos.txt na pasta')
    if args.modo == 'dns' and not hosts:
        parser.error('o modo dns exige --host ou hosts no JSON')
    if args.modo == 'infra' and not inventories:
        parser.error('o modo infra exige --infra-manifest ou infra_manifests no JSON')
    if args.modo == 'historico' and history is None:
        parser.error('o modo historico não pode usar --sem-historico')
    print('\n=== GERADOR / VALIDADOR DE PROXIES ===\n')
    protocol = args.protocolo
    while protocol not in ('http', 'socks4', 'socks5'):
        protocol = input('protocolo [1=SOCKS5, 2=SOCKS4, 3=HTTP]: ').strip().lower()
        protocol = {'1': 'socks5', '2': 'socks4', '3': 'http'}.get(protocol, protocol)
    max_ms = args.latencia or ask_number('latência máxima (ms)', 170)
    goal = args.quantidade or ask_number('quantos proxies funcionais salvar', 10)
    output = args.saida or Path(f'proxies_{protocol}_{time.strftime("%Y%m%d_%H%M%S")}_{time.time_ns() % 1000000:06d}.txt')
    workers = args.conexoes
    saved = set()
    seen_exits = None if args.permitir_saida_repetida else set()
    origins = {}
    if output.exists():
        parser.error(f'o arquivo de saída já existe: {output}')
    print('[conexão direta] verificando os dois serviços de identificação de IP...')
    try:
        validator = make_validator(args)
    except KeyboardInterrupt:
        print('\nbusca interrompida.')
        return 2
    except (ValueError, RequestFailure) as exc:
        print(f'erro: {exc}', file=sys.stderr)
        return 1
    context = {'protocol': protocol, 'target_url': args.alvo, 'expected_text': args.contem, 'max_latency_ms': max_ms, 'confirmations': args.confirmacoes, 'distinct_exits': seen_exits is not None, 'search': args.busca, 'countries': args.paises, 'retry_failure_hours': retry_hours}
    def remember(candidate, latency):
        if history is not None:
            try:
                history.approved(protocol, candidate, latency)
            except (OSError, ValueError) as exc:
                print(f'[histórico não gravado] {type(exc).__name__}; o TXT foi preservado')
    print(f'\nsaída: {output.resolve()}\nCtrl+C interrompe e mantém os aprovados já salvos.')
    print('a latência inclui conexão, negociação, TLS e resposta HTTPS.')
    print(f'cada proxy precisa passar em {args.confirmacoes} confirmações; a maior latência é exibida.')
    print('a saída deve diferir da conexão direta e permanecer igual entre as confirmações.')
    if args.alvo:
        print('alvo: exige resposta HTTP 2xx' + (' e o texto informado.' if args.contem is not None else '.'))
    print(f'modo: {args.modo}; todas as origens usam o mesmo teste e limite de latência.')
    print('a busca continua até atingir a meta ou receber Ctrl+C.\n')
    print(f'estado: {args.estado.resolve()} | fontes: coleta nova em toda execução')
    print('aprovados: bloqueados permanentemente')
    print(f'falhas temporárias: espera inicial de {retry_hours}h, aumentando após novas falhas' if retry_hours else 'falhas anteriores: reteste desativado')
    print(f'países: {args.paises}')
    print(f'busca: {args.busca} | fontes renovadas a cada {args.atualizar_minutos}min enquanto aberto')
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidentally replacing a previous result.
    with SourceState(args.estado) as state, output.open('x', encoding='utf-8') as stream, ReportBundle(output, context, origins) as report:
        if history is not None:
            for previous_protocol, entries in history.data.items():
                state.protect_approved(previous_protocol, entries)
        def record_result(candidate, result, selected):
            if isinstance(result, ValidationResult):
                state.record(protocol, candidate, result.latency_ms if result.ok else None, reason=result.error, approved=selected)
            else:
                state.record(protocol, candidate, result, approved=selected)
            report.record(candidate, result, selected)
        try:
            round_number = 0
            while len(saved) < goal:
                round_number += 1
                print(f'[rodada {round_number}] preparando candidatos...')
                candidates, counts = build_candidates(
                    protocol, args.modo, files, args.fonte,
                    history=history.candidates(protocol) if history else (), apis=apis, hosts=hosts, inventories=inventories,
                    cache=state, force_refresh=round_number == 1, websites=True,
                    origins=origins,
                    expanded=args.busca == 'ampla', refresh_seconds=args.atualizar_minutos * 60, countries=args.paises,
                )
                before_filter = len(candidates)
                # As fontes já entregam [credenciais@]IPv4:porta. Não registre o IP
                # da conexão nem quando uma lista o inclui como candidato.
                candidates = [
                    item for item in candidates
                    if item.rsplit('@', 1)[-1].rsplit(':', 1)[0] not in validator.direct_ips
                ]
                candidates = state.unseen(protocol, candidates, retry_hours)
                candidates = [candidate for candidate in candidates if candidate not in saved]
                candidates.sort(key=lambda value: int(bool(origins.get(value)) and all(name.endswith('(protocolo a confirmar)') for name in origins[value])))
                print('[origens] ' + ' | '.join(f'{name}: {count}' for name, count in counts.items()))
                print(f'[fila] {len(candidates)} candidatos únicos para testar')
                print(f'[repetidos] {before_filter - len(candidates)} descartados antes de conectar')
                print('[histórico] ' + ' | '.join(f'{name}: {count}' for name, count in state.last_filter.items()))
                report.update_pool({'round': round_number, 'collected': before_filter, 'eligible': len(candidates), 'filter': dict(state.last_filter), 'sources': counts})
                if candidates:
                    target_ip = None
                    if protocol == 'socks4':
                        try:
                            target_ip = socket.gethostbyname(TARGET_HOST)
                        except OSError as exc:
                            # Sem DNS local, cada negociação SOCKS4 tenta resolver de novo.
                            print(f'[DNS indisponível] {exc}')
                    test_batch(candidates, protocol, max_ms, goal, workers, saved, stream, tester=validator, target_ip=target_ip, confirmations=args.confirmacoes, on_approved=remember, on_result=record_result, seen_exits=seen_exits)
                    state.flush()
                if args.uma_rodada:
                    break
                if len(saved) < goal:
                    pause = REFRESH_SECONDS
                    print(f'[aguardando] {len(saved)}/{goal}; nova rodada em {pause}s.')
                    time.sleep(pause)
        except KeyboardInterrupt:
            print('\nbusca interrompida.')
    print(f'\n{len(saved)}/{goal} proxies aprovados salvos em {output.resolve()}')
    print(f'URLs para scripts: {output.with_suffix(".urls.txt").resolve()}')
    print(f'relatórios: {output.with_suffix(".json").resolve()} | {output.with_suffix(".csv").resolve()}')
    return 0 if len(saved) >= goal else 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\nbusca interrompida.')
        sys.exit(130)
    except EOFError:
        print('erro: entrada interrompida (fim de arquivo)', file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f'erro: {exc}', file=sys.stderr)
        sys.exit(1)
