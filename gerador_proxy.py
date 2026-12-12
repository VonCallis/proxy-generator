"""Combina fontes e candidatos numéricos; salva somente proxies validados."""

import argparse
import base64
import hashlib
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
import http.client
import ipaddress
import json
from itertools import zip_longest
from math import gcd
from pathlib import Path
import random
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
from validacao_proxy import Validator, Transport, ValidationResult, RequestFailure, validate_url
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
DEFAULT_PORTS = {
    'http': (80, 8080, 3128, 8000, 8888, 8118, 8081, 999),
    'socks4': (1080, 4145, 4153, 5678, 9050),
    'socks5': (1080, 1081, 10808, 9050, 4145, 7777),
}


def public_address(address):
    return address.is_global and not address.is_multicast and not address.is_reserved


def parse_candidates(text, protocol):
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
        return parse_candidates_loose(response.read(8_000_000).decode('utf-8', errors='replace'), protocol)


def collect(protocol):
    feeds = tuple(SOURCES) + tuple(PROTOCOL_SOURCES.get(protocol, ()))
    batches = [[] for _ in feeds]
    with ThreadPoolExecutor(max_workers=min(len(feeds), 16)) as pool:
        futures = {pool.submit(download_source, source.format(protocol=protocol), protocol): index for index, source in enumerate(feeds)}
        for future in as_completed(futures):
            try:
                batches[futures[future]] = future.result()
            except Exception as exc:
                print(f'[fonte indisponível] {feeds[futures[future]]}: {exc}')
    return list(dict.fromkeys(candidate for batch in batches for candidate in batch))


def generate_numeric(count, ports, networks=(), rng=None):
    """Sample numeric IPv4:port pairs without expanding a subnet into memory."""
    if count <= 0:
        return []
    ports = tuple(dict.fromkeys(int(port) for port in ports))
    if not ports or any(not 1 <= port <= 65535 for port in ports):
        raise ValueError('portas numéricas devem estar entre 1 e 65535')
    networks = list(ipaddress.collapse_addresses(
        ipaddress.IPv4Network(value, strict=False) for value in (networks or ('0.0.0.0/0',))
    ))
    cumulative = []
    address_count = 0
    for network in networks:
        address_count += network.num_addresses
        cumulative.append(address_count)
    capacity = address_count * len(ports)
    rng = rng or random.SystemRandom()
    start = rng.randrange(capacity)
    step = rng.randrange(1, capacity) if capacity > 1 else 1
    while gcd(step, capacity) != 1:
        step = rng.randrange(1, capacity)
    candidates = []
    # A coprime stride visits each pair at most once, including tiny /32 pools.
    # The work cap prevents private/reserved-only inputs from looping forever.
    for index in range(min(capacity, max(1000, count * 40))):
        slot = (start + index * step) % capacity
        address_index, port_index = divmod(slot, len(ports))
        network_index = bisect_right(cumulative, address_index)
        previous = cumulative[network_index - 1] if network_index else 0
        network = networks[network_index]
        address = ipaddress.IPv4Address(int(network.network_address) + address_index - previous)
        if not public_address(address):
            continue
        if network.prefixlen < 31 and address in (network.network_address, network.broadcast_address):
            continue
        candidates.append(f'{address}:{ports[port_index]}')
        if len(candidates) == count:
            break
    return candidates


def merge_candidates(*groups):
    """Interleave inputs so numeric and local candidates do not wait behind lists."""
    seen = set()
    merged = []
    for row in zip_longest(*groups):
        for candidate in row:
            if candidate is not None and candidate not in seen:
                seen.add(candidate)
                merged.append(candidate)
    return merged


def build_candidates(protocol, mode, files=(), urls=(), numeric_count=1000, networks=(), ports=None, *, history=(), apis=(), hosts=(), inventories=(), cache=None, force_refresh=False, websites=False, origins=None, expanded=False, refresh_seconds=300, countries='br'):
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
    if mode in ('misto', 'numerico'):
        groups['numéricos'] = generate_numeric(numeric_count, ports or DEFAULT_PORTS[protocol], networks)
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
            origins.setdefault(candidate, []).append('histórico')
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


def negotiate(sock, protocol, host, ipv4, deadline, username=None, password=None, destination_port=443):
    port = struct.pack('!H', destination_port)
    if protocol == 'http':
        authentication = ''
        if username is not None:
            token = base64.b64encode(f'{username}:{password or ""}'.encode('utf-8')).decode('ascii')
            authentication = f'Proxy-Authorization: Basic {token}\r\n'
        send(sock, f'CONNECT {host}:{destination_port} HTTP/1.1\r\nHost: {host}:{destination_port}\r\n{authentication}\r\n'.encode('ascii'), deadline)
        header = bytearray()
        while not header.endswith(b'\r\n\r\n'):
            if len(header) >= 16384:
                raise ValueError('cabeçalho do proxy muito grande')
            header.extend(recv_exact(sock, 1, deadline))
        status = header.split(b'\r\n', 1)[0].split()
        if len(status) >= 2 and status[1] == b'407':
            raise RequestFailure('autenticacao', 'proxy', 407)
        if len(status) < 2 or not status[0].startswith(b'HTTP/') or not status[1].isdigit():
            raise RequestFailure('resposta_invalida', 'proxy')
        code = int(status[1])
        if code != 200:
            raise RequestFailure(f'http_{code}', 'proxy', code)
    elif protocol == 'socks4':
        if password is not None:
            raise ValueError('SOCKS4 não suporta autenticação por senha')
        user_id = (username or '').encode('utf-8')
        send(sock, b'\x04\x01' + port + socket.inet_aton(ipv4) + user_id + b'\x00', deadline)
        reply = recv_exact(sock, 8, deadline)
        if reply[:2] != b'\x00\x5a':
            raise ConnectionError('SOCKS4 recusou conexão')
    elif protocol == 'socks5':
        send(sock, b'\x05\x02\x00\x02' if username is not None else b'\x05\x01\x00', deadline)
        method = recv_exact(sock, 2, deadline)
        if method == b'\x05\x02' and username is not None:
            user = username.encode('utf-8')
            secret = (password or '').encode('utf-8')
            if not 1 <= len(user) <= 255 or not 1 <= len(secret) <= 255:
                raise ValueError('usuário e senha SOCKS5 devem ter 1 a 255 bytes')
            send(sock, b'\x01' + bytes([len(user)]) + user + bytes([len(secret)]) + secret, deadline)
            if recv_exact(sock, 2, deadline) != b'\x01\x00':
                raise ConnectionError('SOCKS5 recusou usuário/senha')
        elif method != b'\x05\x00':
            raise ConnectionError('SOCKS5 recusou o método de autenticação')
        domain = host.encode('idna')
        send(sock, b'\x05\x01\x00\x03' + bytes([len(domain)]) + domain + port, deadline)
        reply = recv_exact(sock, 4, deadline)
        if reply[:3] != b'\x05\x00\x00':
            raise ConnectionError('SOCKS5 recusou destino')
        if reply[3] == 1:
            length = 4
        elif reply[3] == 4:
            length = 16
        elif reply[3] == 3:
            length = recv_exact(sock, 1, deadline)[0]
        else:
            raise ValueError('resposta SOCKS5 inválida')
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
                # HTTPResponse handles chunked bodies; each socket read uses the remaining deadline.
                remaining(secure, deadline)
                response = http.client.HTTPResponse(secure)
                try:
                    response.begin()
                    body = bytearray()
                    while len(body) < 16384:
                        remaining(secure, deadline)
                        chunk = response.read1(min(2048, 16384 - len(body)))
                        if not chunk:
                            break
                        body.extend(chunk)
                    elapsed = (time.monotonic() - started) * 1000
                    fields = dict(line.split('=', 1) for line in body.decode('utf-8').splitlines() if '=' in line)
                    ipaddress.ip_address(fields.get('ip', ''))
                    if response.status == 200 and fields.get('h') == TARGET_HOST and elapsed <= max_ms:
                        return elapsed
                finally:
                    response.close()
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return None


def confirm_candidate(candidate, protocol, max_ms, target_ip, tester, confirmations):
    latencies = []
    samples = []
    for _ in range(confirmations):
        result = tester(candidate, protocol, max_ms, target_ip)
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
        if latency is None or not 0 <= latency <= max_ms:
            if isinstance(result, ValidationResult):
                return replace(result, ok=False, error='latencia_excedida', samples_ms=latencies)
            return None
        latencies.append(latency)
    if samples:
        services = list(dict.fromkeys(service for sample in samples for service in sample.identity_services))
        return replace(samples[-1], latency_ms=max(latencies), samples_ms=latencies, median_ms=median(latencies), jitter_ms=max(latencies)-min(latencies), identity_services=services)
    return max(latencies)


def test_batch(candidates, protocol, max_ms, goal, workers, saved, stream, tester=probe, target_ip=None, confirmations=2, on_approved=None, on_tested=None, on_result=None, seen_exits=None):
    iterator = iter(candidates)
    pool = ThreadPoolExecutor(max_workers=workers)
    pending = set()
    tested = 0
    try:
        def fill():
            while len(pending) < workers:
                candidate = next(iterator, None)
                if candidate is None:
                    break
                future = pool.submit(confirm_candidate, candidate, protocol, max_ms, target_ip, tester, confirmations)
                future.candidate = candidate
                pending.add(future)
        fill()
        while pending and len(saved) < goal:
            future = next(as_completed(pending))
            pending.remove(future)
            result = future.result()
            if isinstance(result, ValidationResult) and result.ok and seen_exits is not None and result.exit_ip in seen_exits:
                result = replace(result, ok=False, error='saida_duplicada', stage='ip_saida')
            latency = result.latency_ms if isinstance(result, ValidationResult) and result.ok else (None if isinstance(result, ValidationResult) else result)
            tested += 1
            candidate = future.candidate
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
                if not future.cancelled():
                    result = future.result()
                    latency = result.latency_ms if isinstance(result, ValidationResult) and result.ok else (None if isinstance(result, ValidationResult) else result)
                    if on_tested is not None:
                        on_tested(future.candidate, latency)
                    if on_result is not None:
                        on_result(future.candidate, result, False)


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('informe um inteiro maior que zero')
    return number

def connection_limit(value):
    number = positive(value)
    if number > MAX_WORKERS:
        raise argparse.ArgumentTypeError(f'use no máximo {MAX_WORKERS} conexões')
    return number


def numeric_limit(value):
    count = positive(value)
    if count > 100000:
        raise argparse.ArgumentTypeError('use até 100000 candidatos numéricos por rodada')
    return count


def parse_ports(value):
    try:
        ports = tuple(dict.fromkeys(int(part.strip()) for part in value.split(',')))
    except ValueError as exc:
        raise argparse.ArgumentTypeError('informe portas separadas por vírgula, como 1080,8080') from exc
    if not ports or any(not 1 <= port <= 65535 for port in ports):
        raise argparse.ArgumentTypeError('as portas devem estar entre 1 e 65535')
    return ports


def parse_network(value):
    try:
        return str(ipaddress.IPv4Network(value, strict=False))
    except ValueError as exc:
        raise argparse.ArgumentTypeError('informe um IPv4 ou uma faixa CIDR válida') from exc


def source_url(value):
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise argparse.ArgumentTypeError('a fonte deve ser uma URL HTTP ou HTTPS')
    return value


def nonnegative(value):
    number = int(value)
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
    parser = argparse.ArgumentParser(description='Combina listas, arquivos, URLs e IPs numéricos; salva somente proxies aprovados.')
    parser.add_argument('--protocolo', choices=('http', 'socks4', 'socks5'))
    parser.add_argument('--latencia', type=positive, help='limite da requisição HTTPS completa, em ms')
    parser.add_argument('--quantidade', type=positive, help='quantidade exata de proxies únicos para salvar')
    parser.add_argument('--conexoes', type=connection_limit, default=40, help=f'testes simultâneos (padrão: 40, máximo: {MAX_WORKERS})')
    parser.add_argument('--confirmacoes', type=positive, default=2, help='requisições aprovadas por proxy antes de salvar (padrão: 2)')
    parser.add_argument('--saida', type=Path, help='arquivo TXT de saída (um IP:PORTA por linha)')
    parser.add_argument('--modo', choices=('sites', 'completo', 'misto', 'listas', 'numerico', 'arquivos', 'apis', 'dns', 'historico', 'infra'), default='sites', help='origem dos candidatos (padrão: sites; completo = sites + listas + APIs, máximo volume)')
    parser.add_argument('--entrada', type=Path, action='append', default=[], help='arquivo de candidatos; pode repetir esta opção')
    parser.add_argument('--fonte', type=source_url, action='append', default=[], help='URL extra de lista TXT; aceita {protocol}; pode repetir')
    parser.add_argument('--candidatos', type=numeric_limit, default=1000, help='pares numéricos por rodada (padrão: 1000, máximo: 100000)')
    parser.add_argument('--portas', type=parse_ports, help='portas para geração numérica, separadas por vírgula')
    parser.add_argument('--faixa', type=parse_network, action='append', default=[], help='IPv4/CIDR para geração numérica; pode repetir; padrão: IPv4 público global')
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
    parser.add_argument('--alvo', type=validate_url, help='URL que os proxies precisam acessar além da verificação de saída')
    parser.add_argument('--contem', help='texto obrigatório na resposta do alvo; exige --alvo')
    parser.add_argument('--max-corpo', type=positive, default=2097152, help='tamanho máximo da resposta do alvo em bytes (padrão: 2 MiB)')
    parser.add_argument('--permitir-saida-repetida', action='store_true', help='permite endpoints diferentes com o mesmo IP de saída')
    parser.add_argument('--uma-rodada', action='store_true', help='encerra após testar os candidatos atuais, mesmo abaixo da meta')
    args = parser.parse_args()
    retry_hours = args.retentar_falhas_horas if args.retestar_horas is None else args.retestar_horas
    if args.contem is not None and not args.alvo:
        parser.error('--contem exige --alvo')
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
    validator = make_validator(args)
    context = {'protocol': protocol, 'target_url': args.alvo, 'expected_text': args.contem, 'max_latency_ms': max_ms, 'confirmations': args.confirmacoes, 'distinct_exits': seen_exits is not None, 'direct_ips': sorted(validator.direct_ips), 'search': args.busca, 'countries': args.paises, 'retry_failure_hours': retry_hours}
    def remember(candidate, latency):
        if history is not None:
            try:
                history.approved(protocol, candidate, latency)
            except OSError as exc:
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
                    protocol, args.modo, files, args.fonte, args.candidatos, args.faixa, args.portas,
                    history=history.candidates(protocol) if history else (), apis=apis, hosts=hosts, inventories=inventories,
                    cache=state, force_refresh=round_number == 1, websites=True,
                    origins=origins,
                    expanded=args.busca == 'ampla', refresh_seconds=args.atualizar_minutos * 60, countries=args.paises,
                )
                before_filter = len(candidates)
                candidates = state.unseen(protocol, candidates, retry_hours)
                candidates = [candidate for candidate in candidates if candidate not in saved]
                candidates.sort(key=lambda value: int(bool(origins.get(value)) and all(name.endswith('(protocolo a confirmar)') for name in origins[value])))
                print('[origens] ' + ' | '.join(f'{name}: {count}' for name, count in counts.items()))
                print(f'[fila] {len(candidates)} candidatos únicos para testar')
                print(f'[repetidos] {before_filter - len(candidates)} descartados antes de conectar')
                print('[histórico] ' + ' | '.join(f'{name}: {count}' for name, count in state.last_filter.items()))
                report.update_pool({'round': round_number, 'collected': before_filter, 'eligible': len(candidates), 'filter': dict(state.last_filter), 'sources': counts})
                if candidates:
                    try:
                        target_ip = socket.gethostbyname(TARGET_HOST) if protocol == 'socks4' else None
                    except OSError as exc:
                        print(f'[DNS indisponível] {exc}')
                    else:
                        test_batch(candidates, protocol, max_ms, goal, workers, saved, stream, tester=validator, target_ip=target_ip, confirmations=args.confirmacoes, on_approved=remember, on_result=record_result, seen_exits=seen_exits)
                        state.flush()
                if args.uma_rodada:
                    break
                if len(saved) < goal:
                    pause = 1 if args.modo == 'numerico' else REFRESH_SECONDS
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
    except (OSError, EOFError, ValueError, sqlite3.Error) as exc:
        print(f'erro: {exc}', file=sys.stderr)
        sys.exit(1)
