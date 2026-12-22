"""Histórico, APIs, DNS e inventário de servidores próprios, sem dependências."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import quote, unquote, urlsplit


DEFAULT_APIS = (
    {'name': 'ProxyScrape', 'format': 'text', 'url': 'https://api.proxyscrape.com/v2/?request=getproxies&protocol={protocol}&timeout=10000&country=all&ssl=all&anonymity=all'},
    {'name': 'Geonode', 'format': 'json', 'data_field': 'data', 'url': 'https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols={protocol}'},
)

PROTOCOLS = ('http', 'socks4', 'socks5')
# Rótulos publicados pelos provedores que equivalem a um dos três protocolos testados.
PROTOCOL_ALIASES = {
    'http': 'http', 'https': 'http',
    'socks4': 'socks4', 'socks4a': 'socks4',
    'socks5': 'socks5', 'socks5h': 'socks5',
}
MAX_RESPONSE_BYTES = 8_000_000
MAX_ENDPOINT_LENGTH = 300
DEFAULT_TIMEOUT = 20
MAX_TIMEOUT = 60
HOST_PATTERN = re.compile(r'[0-9a-z._\-:]+')


def canonical_protocol(value):
    """Normaliza rótulos públicos (HTTPS, socks5h, SOCKS4A) para http/socks4/socks5."""
    if not isinstance(value, str):
        return None
    return PROTOCOL_ALIASES.get(value.strip().lower())


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    def render(self, host=None):
        credentials = ''
        if self.username is not None:
            credentials = quote(self.username, safe='')
            if self.password is not None:
                credentials += ':' + quote(self.password, safe='')
            credentials += '@'
        return f'{credentials}{host or self.host}:{self.port}'


def public_ipv4(host):
    try:
        address = host if isinstance(host, ipaddress.IPv4Address) else ipaddress.IPv4Address(host.strip() if isinstance(host, str) else host)
    except (ValueError, TypeError):
        return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def endpoint(value, protocol):
    if not isinstance(value, str):
        raise ValueError('endpoint inválido')
    value = value.strip().lstrip('\ufeff')
    if not value or len(value) > MAX_ENDPOINT_LENGTH:
        raise ValueError('endpoint inválido')
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError('endpoint inválido')
    try:
        parsed = urlsplit(value if '://' in value else f'{protocol}://{value}')
        port = parsed.port
    except ValueError as exc:
        raise ValueError('endpoint ou protocolo inválido') from exc
    if parsed.scheme != protocol or not parsed.hostname or port is None:
        raise ValueError('endpoint ou protocolo inválido')
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment or not 1 <= port <= 65535:
        raise ValueError('endpoint inválido')
    host = parsed.hostname.rstrip('.').lower()
    if not host or len(host) > 253:
        raise ValueError('endpoint inválido')
    if not host.isascii():
        try:
            host = host.encode('idna').decode('ascii')
        except UnicodeError as exc:
            raise ValueError('endpoint inválido') from exc
    if not HOST_PATTERN.fullmatch(host):
        raise ValueError('endpoint inválido')
    if re.fullmatch(r'[0-9.]+', host) and not public_ipv4(host):
        # Números com pontos precisam ser IPv4 válidos: 999.1.2.3 não é hostname.
        try:
            ipaddress.IPv4Address(host)
        except ValueError as exc:
            raise ValueError('endpoint inválido') from exc
    if ':' in host:
        try:
            ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError('endpoint inválido') from exc
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    if any(character in (username or '') + (password or '') for character in ('\r', '\n', '\x00')):
        raise ValueError('credenciais inválidas')
    return Endpoint(host, port, username, password)


def resolve_entries(entries, protocol, resolve=True):
    """Expand provider hostnames to public IPv4 addresses; never trust DNS blindly."""
    unique = set()
    parsed = []
    for value in entries:
        if not isinstance(value, str):
            continue
        try:
            item = endpoint(value, protocol)
        except (ValueError, OSError, TypeError, UnicodeError):
            continue
        # Hostnames repetidos são comuns em listas públicas: consulte o DNS uma vez só.
        if item in unique:
            continue
        unique.add(item)
        parsed.append(item)
    if not parsed:
        return []
    def expand(item):
        if public_ipv4(item.host):
            return [item.render()]
        try:
            ipaddress.ip_address(item.host)
            return []
        except ValueError:
            if not resolve:
                return []
        try:
            answers = socket.getaddrinfo(item.host, item.port, socket.AF_INET, socket.SOCK_STREAM)
        except (OSError, TypeError, UnicodeError):
            return []
        return list(dict.fromkeys(item.render(answer[4][0]) for answer in answers if public_ipv4(answer[4][0])))
    with ThreadPoolExecutor(max_workers=min(len(parsed), 8)) as pool:
        return list(dict.fromkeys(candidate for batch in pool.map(expand, parsed) for candidate in batch))


def _port_number(value):
    if isinstance(value, bool):
        raise ValueError('porta inválida')
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError('porta inválida')
        return int(value)
    if isinstance(value, str) and re.fullmatch(r'\d{1,5}', value.strip()):
        return int(value.strip())
    raise ValueError('porta inválida')


def combined_endpoint(text, protocol):
    """Lê 'host:porta', 'usuário:senha@host:porta' ou 'esquema://...' quando o esquema combina."""
    text = text.strip()
    if not text:
        return None
    scheme = text.split('://', 1)[0].strip().lower() if '://' in text else protocol
    order = [protocol]
    if scheme != protocol and canonical_protocol(scheme) == protocol:
        order.append(scheme)
    for name in order:
        try:
            return endpoint(text, name).render()
        except ValueError:
            continue
    return None


def api_candidates(payload, protocol, data_field=''):
    for key in data_field.split('.') if data_field else ():
        if not isinstance(payload, dict) or key not in payload:
            raise ValueError(f'campo JSON não encontrado: {data_field}')
        payload = payload[key]
    if isinstance(payload, str):
        return payload.splitlines()
    if not isinstance(payload, list):
        raise ValueError('a resposta da API deve conter uma lista')
    candidates = []
    for row in payload:
        if isinstance(row, str):
            candidates.append(row)
            continue
        if not isinstance(row, dict):
            continue
        protocols = row.get('protocols', row.get('protocol'))
        if isinstance(protocols, str):
            protocols = [protocols]
        if protocols is not None:
            if not isinstance(protocols, (list, tuple, set)):
                continue
            if protocol not in {canonical_protocol(str(value)) for value in protocols}:
                continue
        host = ''
        for key in ('ip', 'host', 'address', 'server', 'proxy', 'endpoint', 'url'):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                host = value.strip()
                break
        if not host or len(host) > MAX_ENDPOINT_LENGTH:
            continue
        if '://' in host or '@' in host:
            # A linha já traz esquema e/ou credenciais completos.
            candidate = combined_endpoint(host, protocol)
            if candidate:
                candidates.append(candidate)
            continue
        raw_port = row.get('port')
        if raw_port is None or raw_port == '':
            name, separator, number = host.rpartition(':')
            if not separator or not name or not re.fullmatch(r'\d{1,5}', number):
                continue
            host, raw_port = name, number
        try:
            port = _port_number(raw_port)
        except (ValueError, TypeError):
            continue
        if not 1 <= port <= 65535:
            continue
        username = row.get('username', row.get('user'))
        password = row.get('password', row.get('pass'))
        if username is not None and not isinstance(username, str):
            continue
        if password is not None and not isinstance(password, str):
            continue
        if any(character in (username or '') + (password or '') for character in ('\r', '\n', '\x00')):
            continue
        candidates.append(Endpoint(host, port, username or None, password or None).render())
    return candidates


def _api_timeout(definition):
    timeout = definition.get('timeout', DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError('timeout da API inválido')
    return timeout


def fetch_api(definition, protocol):
    url = definition['url'].replace('{protocol}', quote(protocol, safe=''))
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('URL da API inválida')
    headers = {'User-Agent': 'ProxyChecker/2.0', 'Accept': 'application/json, text/plain;q=0.9, */*;q=0.8'}
    headers.update(definition.get('headers') or {})
    for header, variable in (definition.get('headers_env') or {}).items():
        value = os.environ.get(variable)
        if not value:
            raise ValueError(f'variável de ambiente ausente: {variable}')
        headers[header] = value
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=_api_timeout(definition)) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError('resposta da API excede 8 MB')
    text = body.decode('utf-8-sig', errors='replace')
    mode = definition.get('format', 'text')
    if mode == 'json' or (mode == 'auto' and text.lstrip().startswith(('[', '{'))):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ValueError('resposta JSON inválida da API') from exc
        field = definition.get('data_field')
        if field is None:
            field = next((name for name in ('data', 'proxies', 'results') if isinstance(payload, dict) and name in payload), '')
        entries = api_candidates(payload, protocol, field)
    else:
        entries = text.splitlines()
    return resolve_entries(entries, protocol)


def error_label(exc):
    """Nome curto do erro: não expõe URLs nem tokens de provedores."""
    if isinstance(exc, urllib.error.HTTPError):
        return f'{type(exc).__name__} {exc.code}'
    return type(exc).__name__


def collect_apis(definitions, protocol):
    if not definitions:
        return []
    batches = []
    with ThreadPoolExecutor(max_workers=min(len(definitions), 8)) as pool:
        futures = [pool.submit(fetch_api, definition, protocol) for definition in definitions]
        for definition, future in zip(definitions, futures):
            try:
                batches.append(future.result())
            except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
                # URLs and exception messages can contain provider tokens.
                print(f'[API indisponível] {definition.get("name", "sem nome")}: {error_label(exc)}')
    return list(dict.fromkeys(candidate for batch in batches for candidate in batch))


class ProxyHistory:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.exists():
            self.data = {}
        else:
            try:
                self.data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            except ValueError as exc:
                raise ValueError('histórico inválido') from exc
        if not isinstance(self.data, dict):
            raise ValueError('histórico inválido')
        for protocol, entries in self.data.items():
            if protocol not in PROTOCOLS or not isinstance(entries, dict):
                raise ValueError('histórico inválido')
            for value, row in entries.items():
                endpoint(value, protocol)
                if not isinstance(row, dict) or not all(
                    isinstance(row.get(key), (int, float)) and not isinstance(row.get(key), bool) and math.isfinite(row.get(key))
                    for key in ('latency_ms', 'checked_at', 'successes')
                ):
                    raise ValueError('registro de histórico inválido')

    def candidates(self, protocol, now=None):
        now = time.time() if now is None else now
        entries = self.data.get(protocol, {})
        ranked = sorted(entries, key=lambda value: (-entries[value]['successes'], entries[value]['latency_ms'], -entries[value]['checked_at']))
        return [value for value in ranked if 0 <= now - entries[value]['checked_at'] <= 7 * 86400]

    def approved(self, protocol, candidate, latency):
        endpoint(candidate, protocol)
        if isinstance(latency, bool) or not isinstance(latency, (int, float)) or not math.isfinite(latency) or latency < 0:
            raise ValueError('latência inválida')
        entries = self.data.setdefault(protocol, {})
        successes = entries.get(candidate, {}).get('successes', 0) + 1
        entries[candidate] = {'latency_ms': latency, 'checked_at': time.time(), 'successes': successes}
        if len(entries) > 5000:
            newest = sorted(entries, key=lambda value: entries[value]['checked_at'], reverse=True)[:5000]
            self.data[protocol] = {value: entries[value] for value in newest}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, prefix=self.path.name+'.', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(self.data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def load_config(path):
    if path is None:
        return {}
    try:
        config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except ValueError as exc:
        raise ValueError(f'JSON de configuração inválido: {Path(path).name}') from exc
    if not isinstance(config, dict):
        raise ValueError('configuração deve ser um objeto JSON')
    for key in ('apis', 'hosts', 'infra_manifests'):
        if key in config and not isinstance(config[key], list):
            raise ValueError(f'{key} deve ser uma lista')
    if any(not isinstance(api, dict) or not isinstance(api.get('url'), str) for api in config.get('apis', [])):
        raise ValueError('cada API precisa de um objeto com URL')
    for api in config.get('apis', []):
        parsed = urlsplit(api['url'])
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError('URL da API deve começar com http:// ou https://')
        if api.get('format', 'text') not in ('text', 'json', 'auto') or not isinstance(api.get('data_field', ''), str):
            raise ValueError('formato ou caminho JSON da API inválido')
        if 'timeout' in api:
            _api_timeout(api)
        for key in ('headers', 'headers_env'):
            headers = api.get(key, {})
            if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
                raise ValueError(f'{key} da API deve mapear textos para textos')
    if any(not isinstance(value, str) for key in ('hosts', 'infra_manifests') for value in config.get(key, [])):
        raise ValueError('hosts e infra_manifests devem conter textos')
    return config


INVENTORY_KEYS = ('proxies', 'endpoints', 'data', 'results', 'list')


def _inventory_payload(payload):
    """Aceita lista direta, objeto com lista de endpoints ou um único endpoint."""
    if isinstance(payload, dict):
        for key in INVENTORY_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return value
        if isinstance(payload.get('host'), str) and 'port' in payload:
            return [payload]
    return payload


def read_inventory(paths, protocol):
    candidates = []
    for path in paths:
        try:
            payload = _inventory_payload(json.loads(Path(path).read_text(encoding='utf-8-sig')))
            candidates.extend(api_candidates(payload, protocol))
        except (OSError, ValueError, TypeError) as exc:
            print(f'[inventário indisponível] {Path(path).name}: {error_label(exc)}')
    return resolve_entries(candidates, protocol)
