"""Histórico, APIs, DNS e inventário de servidores próprios, sem dependências."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import socket
import tempfile
import time
import urllib.request
from urllib.parse import quote, unquote, urlsplit


DEFAULT_APIS = (
    {'name': 'ProxyScrape', 'format': 'text', 'url': 'https://api.proxyscrape.com/v2/?request=getproxies&protocol={protocol}&timeout=10000&country=all&ssl=all&anonymity=all'},
    {'name': 'Geonode', 'format': 'json', 'data_field': 'data', 'url': 'https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols={protocol}'},
)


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
        address = ipaddress.IPv4Address(host)
        return address.is_global and not address.is_multicast and not address.is_reserved
    except ValueError:
        return False


def endpoint(value, protocol):
    value = value.strip()
    parsed = urlsplit(value if '://' in value else f'{protocol}://{value}')
    if parsed.scheme != protocol or not parsed.hostname or parsed.port is None:
        raise ValueError('endpoint ou protocolo inválido')
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment or not 1 <= parsed.port <= 65535:
        raise ValueError('endpoint inválido')
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    if any(character in (username or '') + (password or '') for character in ('\r', '\n', '\x00')):
        raise ValueError('credenciais inválidas')
    return Endpoint(parsed.hostname, parsed.port, username, password)


def resolve_entries(entries, protocol, resolve=True):
    """Expand provider hostnames to public IPv4 addresses; never trust DNS blindly."""
    def expand(value):
        try:
            item = endpoint(value, protocol)
            if public_ipv4(item.host):
                return [item.render()]
            try:
                ipaddress.ip_address(item.host)
                return []
            except ValueError:
                if not resolve:
                    return []
            answers = socket.getaddrinfo(item.host, item.port, socket.AF_INET, socket.SOCK_STREAM)
            return list(dict.fromkeys(item.render(answer[4][0]) for answer in answers if public_ipv4(answer[4][0])))
        except (ValueError, OSError):
            return []
    entries = list(entries)
    if not entries:
        return []
    with ThreadPoolExecutor(max_workers=min(len(entries), 8)) as pool:
        return list(dict.fromkeys(candidate for batch in pool.map(expand, entries) for candidate in batch))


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
        if protocols is not None and (not isinstance(protocols, list) or protocol not in protocols):
            continue
        host = row.get('ip', row.get('host', row.get('address')))
        try:
            port = int(row.get('port', 0))
            if not isinstance(host, str) or not 1 <= port <= 65535:
                continue
            username = row.get('username')
            password = row.get('password')
            if username is not None and not isinstance(username, str):
                continue
            if password is not None and not isinstance(password, str):
                continue
            candidates.append(Endpoint(host, port, username, password).render())
        except (ValueError, TypeError):
            continue
    return candidates


def fetch_api(definition, protocol):
    url = definition['url'].replace('{protocol}', protocol)
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('URL da API inválida')
    headers = {'User-Agent': 'ProxyChecker/2.0', **definition.get('headers', {})}
    for header, variable in definition.get('headers_env', {}).items():
        value = os.environ.get(variable)
        if not value:
            raise ValueError(f'variável de ambiente ausente: {variable}')
        headers[header] = value
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        body = response.read(8_000_001)
    if len(body) > 8_000_000:
        raise ValueError('resposta da API excede 8 MB')
    text = body.decode('utf-8-sig', errors='replace')
    mode = definition.get('format', 'text')
    if mode == 'json' or (mode == 'auto' and text.lstrip().startswith(('[', '{'))):
        payload = json.loads(text)
        field = definition.get('data_field')
        if field is None:
            field = next((name for name in ('data', 'proxies', 'results') if isinstance(payload, dict) and name in payload), '')
        entries = api_candidates(payload, protocol, field)
    else:
        entries = text.splitlines()
    return resolve_entries(entries, protocol)


def collect_apis(definitions, protocol):
    if not definitions:
        return []
    batches = []
    with ThreadPoolExecutor(max_workers=min(len(definitions), 8)) as pool:
        futures = [pool.submit(fetch_api, definition, protocol) for definition in definitions]
        for definition, future in zip(definitions, futures):
            try:
                batches.append(future.result())
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # URLs and exception messages can contain provider tokens.
                print(f'[API indisponível] {definition.get("name", "sem nome")}: {type(exc).__name__}')
    return list(dict.fromkeys(candidate for batch in batches for candidate in batch))


class ProxyHistory:
    def __init__(self, path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
        if not isinstance(self.data, dict):
            raise ValueError('histórico inválido')
        for protocol, entries in self.data.items():
            if protocol not in ('http', 'socks4', 'socks5') or not isinstance(entries, dict):
                raise ValueError('histórico inválido')
            for value, row in entries.items():
                endpoint(value, protocol)
                if not isinstance(row, dict) or not all(isinstance(row.get(key), (int, float)) for key in ('latency_ms', 'checked_at', 'successes')):
                    raise ValueError('registro de histórico inválido')

    def candidates(self, protocol, now=None):
        now = time.time() if now is None else now
        entries = self.data.get(protocol, {})
        ranked = sorted(entries, key=lambda value: (-entries[value]['successes'], entries[value]['latency_ms'], -entries[value]['checked_at']))
        return [value for value in ranked if 0 <= now - entries[value]['checked_at'] <= 7 * 86400]

    def approved(self, protocol, candidate, latency):
        endpoint(candidate, protocol)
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
    config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError('configuração deve ser um objeto JSON')
    for key in ('apis', 'hosts', 'infra_manifests'):
        if key in config and not isinstance(config[key], list):
            raise ValueError(f'{key} deve ser uma lista')
    if any(not isinstance(api, dict) or not isinstance(api.get('url'), str) for api in config.get('apis', [])):
        raise ValueError('cada API precisa de um objeto com URL')
    for api in config.get('apis', []):
        if api.get('format', 'text') not in ('text', 'json', 'auto') or not isinstance(api.get('data_field', ''), str):
            raise ValueError('formato ou caminho JSON da API inválido')
        for key in ('headers', 'headers_env'):
            headers = api.get(key, {})
            if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
                raise ValueError(f'{key} da API deve mapear textos para textos')
    if any(not isinstance(value, str) for key in ('hosts', 'infra_manifests') for value in config.get(key, [])):
        raise ValueError('hosts e infra_manifests devem conter textos')
    return config


def read_inventory(paths, protocol):
    candidates = []
    for path in paths:
        try:
            payload = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            candidates.extend(api_candidates(payload, protocol))
        except (OSError, ValueError):
            print(f'[inventário indisponível] {Path(path).name}')
    return resolve_entries(candidates, protocol)
