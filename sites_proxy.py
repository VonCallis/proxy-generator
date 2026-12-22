"""Adaptadores para listas BR e globais; não executa JS remoto."""

from concurrent.futures import ThreadPoolExecutor
import base64
import html
import json
import re
import threading
import shutil
import subprocess
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlencode, urlsplit, parse_qs

from fontes_proxy import api_candidates, canonical_protocol, endpoint, error_label, public_ipv4


WEBSITES = (
    ('Spys.one BR', 'https://spys.one/free-proxy-list/BR/', 'spys'),
    ('FreeProxy.World BR', 'https://www.freeproxy.world/?country=BR', 'world'),
    # This is the public snapshot used by /assets/js/free-proxy.js on Proxy5.
    ('Proxy5 BR', 'https://proxy5.net/assets/data/free-proxies.json', 'proxy5'),
    ('ProxySpace BR', 'https://proxyspace.pro/country/br/{protocol}.txt', 'text'),
    ('ProxyScrape BR', 'https://api.proxyscrape.com/v2/?request=getproxies&protocol={protocol}&timeout=10000&country=BR&ssl=all&anonymity=all', 'text'),
    ('ProxyScrape v4 BR', 'https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&country=BR&protocol={protocol}&proxy_format=ipport&format=text', 'text'),
    ('ProxyLister BR', 'https://proxylister.com/free-proxies/country/brazil', 'lister'),
    ('Scrappey BR', 'https://scrappey.com/tools/free-proxy-lists/country/br', 'scrappey'),
    # "proxyo2 BR" (https://proxyo2.com/countries/BR) saiu da lista: o site responde
    # Cloudflare 525 em todas as rotas, inclusive na raiz, então nunca traz proxies.
    ('Privasto BR', 'https://privasto.com/free-proxy-list/brazil', 'privasto'),
    ('Rola IP BR', 'https://rola-ip.co/pt/tools/free-proxy-list/country/br/', 'rola'),
    ('JustFreeProxies BR', 'https://justfreeproxies.com/free-proxy-list/br.json', 'country_json'),
    ('Databay BR', 'https://databay.com/free-proxy-list/brazil', 'databay'),
    ('ProxyNova BR', 'https://www.proxynova.com/proxy-server-list/country-br/', 'nova'),
    ('Proxifly BR', 'https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/countries/BR/data.txt', 'text'),
    ('monosans BR', 'https://raw.githubusercontent.com/monosans/proxy-list/main/proxies.json', 'geo_json'),
    ('Geonode BR', 'https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols={protocol}&country=BR', 'geo_json'),
)


GLOBAL_WEBSITES = (
    ('Proxifly global', 'https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/{protocol}/data.txt', 'text'),
    ('monosans global', 'https://raw.githubusercontent.com/monosans/proxy-list/main/proxies.json', 'global_geo_json'),
    ('ProxyScrape global', 'https://api.proxyscrape.com/v2/?request=getproxies&protocol={protocol}&timeout=10000&country=all&ssl=all&anonymity=all', 'text'),
    ('ProxySpace global', 'https://proxyspace.pro/{protocol}.txt', 'text'),
    ('Geonode global', 'https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols={protocol}', 'global_geo_json'),
    ('TheSpeedX global', 'https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/{protocol}.txt', 'text'),
)


# Instantâneo dos grupos por país. collect_sites lê WEBSITES/GLOBAL_WEBSITES na hora,
# para que testes e configurações possam substituí-los.
WEBSITE_GROUPS = {'br': WEBSITES, 'todos': WEBSITES + GLOBAL_WEBSITES}

SUPPORTED_SCHEMES = ('http', 'https', 'socks4', 'socks4a', 'socks5', 'socks5h')
CHALLENGE_MARKERS = (
    'just a moment...', 'enable javascript and cookies to continue',
    'cf-browser-verification', '_cf_chl_opt', 'challenge-platform', 'cf_chl_',
)
MAX_CELL_CHARS = 200_000
MAX_BODY_CHARS = 4_000_000
MAX_TAG_CHARS = 2_000
MAX_PAGES = 20
PAGE_WORKERS = 3
SITE_TIMEOUT = 25
MAX_SITE_BYTES = 24_000_000
SITE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/json,text/plain;q=0.9,*/*;q=0.8',
    'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache',
}
COUNTRY_ATTR = re.compile(r'data-(?:cc|country-code)=["\x27]([A-Za-z]{2})["\x27]', re.I)
COUNTRY_NAME = re.compile(r'data-country=["\x27]([^"\x27]{1,40})["\x27]', re.I)
PROTOCOL_ATTR = re.compile(r'(?:data-protocol|data-protocols|title|aria-label)=["\x27]([^"\x27]{1,40})["\x27]', re.I)
ADDRESS_PATTERN = re.compile(r'(?<![\d.])((?:\d{1,3}\.){3}\d{1,3}):(\d{1,5})(?![\d.])')


def limited(body, limit=MAX_BODY_CHARS):
    """Documento truncado ao essencial: parsing de HTML nunca precisa de mais."""
    if not isinstance(body, str):
        return ''
    return body[:limit]


def without_scripts(value):
    """Remove blocos <script> em tempo linear; regex de script estoura em HTML grande."""
    lowered = value.lower()
    parts = []
    position = 0
    while True:
        start = lowered.find('<script', position)
        if start < 0:
            parts.append(value[position:])
            return ''.join(parts)
        opening = value.find('>', start)
        parts.append(value[position:start])
        parts.append(' ')
        if opening < 0 or opening - start > 400:
            position = start + 7
            continue
        closing = lowered.find('</script', opening)
        if closing < 0:
            return ''.join(parts)
        end = value.find('>', closing)
        position = len(value) if end < 0 else end + 1


def strip_tags(value):
    """Troca marcações por espaço sem expressão regular ambígua."""
    parts = []
    position = 0
    length = len(value)
    while position < length:
        start = value.find('<', position)
        if start < 0:
            parts.append(value[position:])
            break
        end = value.find('>', start + 1, start + 1 + MAX_TAG_CHARS)
        if end < 0:
            parts.append(value[position:start + 1])
            position = start + 1
            continue
        parts.append(value[position:start])
        parts.append(' ')
        position = end + 1
    return ''.join(parts)


def script_bodies(body, limit=500):
    """Conteúdo dos blocos <script> em tempo linear e com limite de blocos."""
    if not isinstance(body, str):
        return []
    lowered = body.lower()
    bodies = []
    position = 0
    while len(bodies) < limit:
        start = lowered.find('<script', position)
        if start < 0:
            break
        opening = body.find('>', start)
        if opening < 0:
            break
        position = opening + 1
        if body[opening - 1] == '/':
            continue
        closing = lowered.find('</script', opening)
        if closing < 0:
            bodies.append(body[opening + 1:])
            break
        block = body[opening + 1:closing]
        if block.strip():
            bodies.append(block)
        position = closing + 8
    return bodies


def plain(value):
    if not isinstance(value, str):
        return ''
    value = value[:MAX_CELL_CHARS]
    return html.unescape(strip_tags(without_scripts(value))).strip()


def matches_protocol(value, protocol):
    advertised = set(re.findall(r'\b(?:https?|socks[45][ah]?)\b', str(value).lower()))
    return any(canonical_protocol(token) == protocol for token in advertised)


def brazil_cell(value):
    return bool(re.search(r'\b(?:BR|Brazil|Brasil)\b', plain(value), re.I) or re.search(r'(?:alt|title)=["\x27][^"\x27]*Brazil|\bbr\.(?:png|svg|gif|webp)\b', str(value), re.I))


def loose_endpoint(line, protocol):
    """Extrai ip:porta de listas públicas com país, pipes ou comentários na mesma linha."""
    text = line.strip().lstrip('\ufeff')
    if not text or text.startswith(('#', '//', ';')):
        return None
    if '://' in text:
        scheme = text.split('://', 1)[0].strip().lower()
        if scheme in SUPPORTED_SCHEMES and canonical_protocol(scheme) != protocol:
            return None
    for match in ADDRESS_PATTERN.finditer(text):
        host, port = match[1], int(match[2])
        if 1 <= port <= 65535 and public_ipv4(host):
            return f'{host}:{port}'
    return None


def parse_text(body, protocol, loose=True):
    values = []
    for line in limited(body).splitlines():
        line = line.strip().lstrip('\ufeff')
        if not line:
            continue
        try:
            item = endpoint(line, protocol)
        except ValueError:
            item = None
        if item is not None:
            if public_ipv4(item.host):
                values.append(item.render())
            continue
        if not loose:
            continue
        candidate = loose_endpoint(line, protocol)
        if candidate:
            values.append(candidate)
    return list(dict.fromkeys(values))


def _table_address(raw):
    """Interpreta 'ip:porta', 'esquema://usuário:senha@ip:porta' ou só o 'ip'."""
    scheme = ''
    credentials = ''
    text = raw
    match = re.match(r'([A-Za-z][A-Za-z0-9+.\-]{0,9}):/{2}', text)
    if match:
        scheme = match[1]
        text = text[match.end():]
    match = re.match(r'([^@/]{1,80})@', text)
    if match:
        credentials = match[1] + '@'
        text = text[match.end():]
    combined = re.fullmatch(r'((?:\d{1,3}\.){3}\d{1,3}):(\d{1,5})', text)
    if combined:
        return scheme, credentials, combined[1], combined[2], True
    return scheme, credentials, text, '', False


def parse_table(body, protocol, country_column=None, address_column=0):
    candidates = []
    for attrs, row in re.findall(r'<tr\b([^>]*)>(.*?)</tr>', limited(body), re.S | re.I):
        country = COUNTRY_ATTR.search(attrs)
        if country and country[1].upper() != 'BR':
            continue
        named = COUNTRY_NAME.search(attrs)
        if named and named[1].strip().upper() not in ('BR', 'BRA') and not brazil_cell(named[1]):
            continue
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 3 or address_column >= len(cells):
            continue
        if country_column is not None and (country_column >= len(cells) or not brazil_cell(cells[country_column])):
            continue
        scheme, credentials, ip, port, combined = _table_address(re.sub(r'\s+', '', plain(cells[address_column])))
        advertised = cells[address_column + 1:]
        if not combined:
            if address_column + 1 >= len(cells):
                continue
            port = re.sub(r'\s+', '', plain(cells[address_column + 1]))
            advertised = cells[address_column + 2:]
        if not (public_ipv4(ip) and re.fullmatch(r'\d{1,5}', port) and 1 <= int(port) <= 65535):
            continue
        declared = [scheme] if scheme else []
        declared.extend(plain(cell) for cell in advertised)
        declared.extend(value for cell in advertised for value in PROTOCOL_ATTR.findall(cell))
        if matches_protocol(' '.join(declared), protocol):
            candidates.append(f'{credentials}{ip}:{int(port)}')
    return list(dict.fromkeys(candidates))


def _country_code(row):
    for key in ('country_code', 'countryCode', 'country'):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


BRAZIL_CODES = ('BR', 'BRA', 'BRAZIL', 'BRASIL')


def country_matches(value, wanted='BR'):
    """Compara códigos e nomes de país sem depender de maiúsculas."""
    if wanted is None:
        return True
    if not isinstance(value, str):
        return False
    text = value.strip().upper()
    if text == wanted:
        return True
    return wanted == 'BR' and text in BRAZIL_CODES


def parse_country_json(payload, protocol):
    if isinstance(payload, dict):
        rows = payload.get('proxies', [])
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = None
    if not isinstance(rows, list):
        raise ValueError('lista JSON de proxies inválida')
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or not country_matches(_country_code(row)):
            continue
        advertised = row.get('protocol', row.get('protocols', []))
        if isinstance(advertised, (list, tuple, set)):
            advertised = ' '.join(str(value) for value in advertised)
        if not isinstance(advertised, str) or not matches_protocol(advertised, protocol):
            continue
        candidates.extend(parse_text(f'{row.get("ip", "")}:{row.get("port", "")}', protocol))
    return list(dict.fromkeys(candidates))


def parse_geo_json(payload, protocol, country='BR'):
    if not isinstance(payload, (dict, list)):
        raise ValueError('feed de geolocalização inválido')
    if isinstance(payload, list):
        rows = payload
    else:
        rows = next((payload[key] for key in ('data', 'proxies', 'results', 'list') if isinstance(payload.get(key), list)), None)
    if not isinstance(rows, list):
        raise ValueError('feed de geolocalização inválido')
    wanted = None if country is None else str(country).strip().upper()
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_country = row.get('country')
        if row_country is None:
            geo = row.get('geolocation') or {}
            record = geo.get('country') if isinstance(geo, dict) else None
            row_country = record.get('iso_code') if isinstance(record, dict) else None
        if not country_matches(row_country, wanted):
            continue
        normalized = dict(row)
        protocols = row.get('protocols', row.get('protocol', []))
        if isinstance(protocols, str):
            protocols = [protocols]
        if not isinstance(protocols, (list, tuple, set)):
            continue
        normalized['protocols'] = [canonical_protocol(str(value)) or str(value).strip().lower() for value in protocols]
        selected.append(normalized)
    return parse_text('\n'.join(api_candidates(selected, protocol)), protocol)


def small_sum(expression):
    expression = re.sub(r'\s+', '', expression)
    if len(expression) > 64 or not re.fullmatch(r'[+-]?\d+(?:[+-]\d+)*', expression):
        raise ValueError('expressão de substring inválida')
    return sum(int(value) for value in re.findall(r'[+-]?\d+', expression))


NOVA_LIMIT = 20_000
NOVA_SAFE = re.compile(r'[A-Za-z0-9.]{0,64}')
NOVA_REPEAT = re.compile(r'(["\x27])([A-Za-z0-9.]{0,64})\1\.repeat\(\s*(\d{1,3})\s*\)')
NOVA_SUBSTRING = re.compile(
    r'(["\x27])([A-Za-z0-9.]{0,64})\1\.(?:substring|substr|slice)\(\s*([0-9+\- ]{1,32})(?:,\s*([0-9+\- ]{1,32}))?\s*\)'
)
NOVA_REVERSE = re.compile(
    r'(["\x27])([A-Za-z0-9.]{0,64})\1\.split\(\s*(["\x27])\3\s*\)\.reverse\(\)\.join\(\s*\3\3\s*\)'
)
NOVA_ATOB = re.compile(r'atob\(\s*["\x27]([A-Za-z0-9+/=]{1,512})["\x27]\s*\)')
NOVA_CHARCODES = re.compile(
    r'\[([0-9,\s]{1,200})\]\.map\(\s*\(\s*[A-Za-z_$][\w$]*\s*\)\s*=>\s*'
    r'String\.fromCharCode\(\s*[A-Za-z_$][\w$]*\s*(?:([+-])\s*(\d{1,3}))?\s*\)\s*\)\.join\(\s*["\x27]{2}\s*\)'
)
NOVA_FROMCHARCODE = re.compile(r'String\.fromCharCode\(\s*(\d{1,3}(?:\s*,\s*\d{1,3}){0,40})\s*\)')
NOVA_WRITE = re.compile(r'document\.writ(?:e|eln)\(\s*(.*?)\s*\)', re.S)


def _nova_repeat(match):
    value, count = match[2], int(match[3])
    if len(value) * count > 64:
        return None
    return value * count


def _nova_substring(match):
    value = match[2]
    start = max(0, min(len(value), small_sum(match[3])))
    end = max(0, min(len(value), small_sum(match[4]))) if match[4] is not None else len(value)
    first, last = sorted((start, end))
    return value[first:last]


def _nova_reverse(match):
    return match[2][::-1]


def _nova_atob(match):
    decoded = base64.b64decode(match[1], validate=True).decode('ascii')
    return decoded


def _nova_charcodes(match):
    offset = 0
    if match[2]:
        offset = int(match[3]) * (1 if match[2] == '+' else -1)
    return ''.join(chr(int(code) + offset) for code in match[1].split(','))


def _nova_literal_charcodes(match):
    return ''.join(chr(int(code)) for code in match[1].split(','))


NOVA_RULES = (
    (NOVA_REPEAT, _nova_repeat),
    (NOVA_SUBSTRING, _nova_substring),
    (NOVA_REVERSE, _nova_reverse),
    (NOVA_ATOB, _nova_atob),
    (NOVA_CHARCODES, _nova_charcodes),
    (NOVA_FROMCHARCODE, _nova_literal_charcodes),
)


def _nova_reduce_once(text):
    def replace(pattern, handler):
        def substitute(match):
            try:
                value = handler(match)
            except (ValueError, TypeError, OverflowError, UnicodeError):
                return match[0]
            if value is None or not NOVA_SAFE.fullmatch(value):
                return match[0]
            return f'"{value}"'
        return pattern.sub(substitute, text)
    for pattern, handler in NOVA_RULES:
        text = replace(pattern, handler)
    return text


def _nova_final(text):
    match = NOVA_WRITE.fullmatch(text)
    if not match:
        return ''
    inner = match[1]
    expression = []
    pending = 0
    position = 0
    # .concat(x) vira + (x); nada além de literais e '+' é aceito no fim.
    while position < len(inner):
        if inner.startswith('.concat(', position):
            expression.append('+')
            pending += 1
            position += len('.concat(')
            continue
        character = inner[position]
        if character == ')':
            if not pending:
                return ''
            pending -= 1
            position += 1
            continue
        if character == '(':
            return ''
        expression.append(character)
        position += 1
    if pending:
        return ''
    pieces = []
    rest = ''.join(expression).strip()
    while rest:
        literal = re.match(r'^"([A-Za-z0-9.]{0,64})"', rest)
        if not literal:
            return ''
        pieces.append(literal[1])
        rest = rest[literal.end():].lstrip()
        if not rest:
            break
        if not rest.startswith('+'):
            return ''
        rest = rest[1:].lstrip()
    value = ''.join(pieces)
    return value if NOVA_SAFE.fullmatch(value) else ''


def decode_nova_script(script):
    """Reconstrói o endereço a partir das transformações conhecidas; nunca avalia JS remoto.

    Cada transformação é reduzida para um literal seguro, uma por vez, até sobrar
    apenas document.write("...") com literais concatenados.
    """
    if not isinstance(script, str):
        return ''
    text = script.strip().rstrip(';').strip()
    if not text or len(text) > NOVA_LIMIT:
        return ''
    for _ in range(200):
        reduced = _nova_reduce_once(text)
        if reduced == text or len(reduced) >= len(text):
            break
        text = reduced
    return _nova_final(text)


def parse_nova(body, protocol):
    # This feed has no protocol column; enqueue its endpoints for HTTP testing.
    if protocol != 'http':
        return []
    candidates = []
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', limited(body), re.S | re.I):
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 6 or not brazil_cell(cells[5]):
            continue
        try:
            ip = ''
            for cell in cells[:2]:
                for script in script_bodies(cell):
                    ip = decode_nova_script(script)
                    if ip:
                        break
                if ip:
                    break
            if not ip:
                ip = plain(cells[0])
            candidates.extend(parse_text(f'{ip}:{plain(cells[1])}', protocol))
        except (ValueError, UnicodeError, OverflowError):
            continue
    return list(dict.fromkeys(candidates))


def base_token(number, radix):
    digits = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
    if not 2 <= radix <= len(digits) or number < 0:
        raise ValueError('base inválida')
    result = ''
    while number:
        number, digit = divmod(number, radix)
        result = digits[digit] + result
    return result or '0'


def unpack_assignments(body):
    variables = {}
    for program in script_bodies(limited(body)):
        packed = re.search(r"\}\('([^']*)',(\d+),(\d+),'([^']*)'\.split\('[^']*'\)", program)
        if packed:
            code, radix, count, tokens = packed.groups()
            radix, count = int(radix), int(count)
            if not 2 <= radix <= 62 or count > 10000:
                continue
            words = tokens.split('^')
            mapping = {base_token(index, radix): token for index, token in enumerate(words[:count]) if token}
            program = re.sub(r'\b[0-9A-Za-z]+\b', lambda match: mapping.get(match[0], match[0]), code)
        for name, expression in re.findall(r'(?<![\w$])(?:var\s+)?([A-Za-z_$][\w$]*)\s*=\s*([^;]+);', program):
            operands = [value.strip() for value in expression.split('^')]
            if not 1 <= len(operands) <= 16 or any(not re.fullmatch(r'(?:\d{1,9}|[A-Za-z_$][\w$]{0,32})', value) for value in operands):
                continue
            try:
                result = 0
                for value in operands:
                    result ^= int(value) if value.isdigit() else variables[value]
                variables[name] = result
            except KeyError:
                continue
    return variables


def parse_spys(body, protocol):
    body = limited(body)
    variables = unpack_assignments(body)
    candidates = []
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', body, re.S | re.I):
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 2 or not matches_protocol(plain(cells[1]), protocol):
            continue
        address = re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', cells[0])
        if not address or not public_ipv4(address[0]):
            continue
        pairs = re.findall(r'\(\s*([A-Za-z_$][\w$]*|\d+)\s*\^\s*([A-Za-z_$][\w$]*|\d+)\s*\)', cells[0])
        if len(pairs) > 5:
            continue
        try:
            digits = [(int(a) if a.isdigit() else variables[a]) ^ (int(b) if b.isdigit() else variables[b]) for a, b in pairs]
        except KeyError:
            continue
        if not digits or any(not 0 <= digit <= 9 for digit in digits):
            continue
        port = int(''.join(str(digit) for digit in digits))
        if 1 <= port <= 65535:
            candidates.append(f'{address[0]}:{port}')
    return list(dict.fromkeys(candidates))


def parse_proxy5(payload, protocol):
    if not isinstance(payload, dict):
        raise ValueError('lista JSON de proxies inválida')
    rows = payload.get('results', [])
    if not isinstance(rows, list):
        raise ValueError('lista JSON de proxies inválida')
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or row.get('is_working') is False:
            continue
        if not country_matches(_country_code(row)):
            continue
        ip = str(row.get('ip_address', row.get('ip', '')) or '').strip()
        protocols = row.get('protocols', row.get('protocol', []))
        if isinstance(protocols, str):
            protocols = [protocols]
        if not isinstance(protocols, (list, tuple, set)):
            continue
        raw_port = row.get('port', 0)
        if isinstance(raw_port, bool):
            continue
        try:
            port = int(raw_port.strip()) if isinstance(raw_port, str) else int(raw_port)
        except (ValueError, TypeError):
            continue
        if public_ipv4(ip) and 1 <= port <= 65535 and matches_protocol(' '.join(str(value) for value in protocols), protocol):
            candidates.append(f'{ip}:{port}')
    return list(dict.fromkeys(candidates))


def _response_charset(response):
    headers = getattr(response, 'headers', None)
    getter = getattr(headers, 'get_content_charset', None)
    if getter is None:
        return ''
    try:
        return getter() or ''
    except Exception:
        return ''


def _decode_body(body, charset=''):
    if charset:
        try:
            return body.decode(charset, errors='replace')
        except (LookupError, UnicodeError):
            pass
    return body.decode('utf-8', errors='replace')


def challenge_page(text):
    """Página de desafio anti-bot não é lista vazia: avisa em vez de esconder o bloqueio."""
    head = text[:4000].lower()
    return any(marker in head for marker in CHALLENGE_MARKERS)


def _read_site_curl(url, data, original):
    curl = shutil.which('curl.exe') or shutil.which('curl')
    if not curl:
        raise original
    command = [
        curl, '--fail', '--silent', '--show-error', '--location', '--max-redirs', '3',
        '--max-time', str(SITE_TIMEOUT), '--max-filesize', str(MAX_SITE_BYTES),
        '--user-agent', SITE_HEADERS['User-Agent'], '--url', url,
    ]
    if data is not None:
        try:
            command.extend(['--data-raw', bytes(data).decode('ascii')])
        except (UnicodeDecodeError, TypeError) as exc:
            raise ValueError('corpo de formulário inválido') from exc
    try:
        result = subprocess.run(command, capture_output=True, timeout=SITE_TIMEOUT + 5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError('o cliente HTTP alternativo não pôde ser executado') from exc
    if result.returncode:
        raise OSError('o cliente HTTP alternativo também falhou') from original
    return result.stdout


def read_site(url, data=None):
    charset = ''
    try:
        request = urllib.request.Request(url, data=data, headers=dict(SITE_HEADERS))
        with urllib.request.urlopen(request, timeout=SITE_TIMEOUT) as response:
            body = response.read(MAX_SITE_BYTES + 1)
            charset = _response_charset(response)
    except urllib.error.HTTPError as exc:
        # Some public endpoints reject urllib while supporting the OS HTTP client.
        if exc.code not in (403, 406):
            raise
        body = _read_site_curl(url, data, exc)
    if len(body) > MAX_SITE_BYTES:
        raise ValueError('resposta do site excede 24 MB')
    text = _decode_body(body, charset)
    if challenge_page(text):
        raise ValueError('página de desafio do provedor; tente novamente mais tarde')
    return text


ADAPTERS = (
    'spys', 'proxy5', 'country_json', 'geo_json', 'global_geo_json', 'nova', 'databay',
    'text', 'lister', 'scrappey', 'proxyo2', 'privasto', 'rola', 'world',
)


def _json_payload(text):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError('resposta JSON inválida do site') from exc


def fetch_site(url, adapter, protocol, reader=None):
    read = reader or read_site
    if adapter not in ADAPTERS:
        raise ValueError('adaptador de fonte desconhecido')
    if adapter == 'nova' and protocol != 'http':
        return []
    url = url.replace('{protocol}', protocol)
    form = urlencode({'xx00': '', 'xpp': '5', 'xf1': '0', 'xf2': '0', 'xf4': '0', 'xf5': '0'}).encode('ascii') if adapter == 'spys' else None
    text = read(url, form)
    if adapter == 'spys':
        return parse_spys(text, protocol)
    if adapter == 'proxy5':
        return parse_proxy5(_json_payload(text), protocol)
    if adapter == 'country_json':
        return parse_country_json(_json_payload(text), protocol)
    if adapter == 'geo_json':
        return parse_geo_json(_json_payload(text), protocol)
    if adapter == 'global_geo_json':
        return parse_geo_json(_json_payload(text), protocol, country=None)
    if adapter == 'nova':
        return parse_nova(text, protocol)
    if adapter == 'databay':
        headings = re.findall(r'<h1\b[^>]*>(.*?)</h1>', limited(text), re.S | re.I)
        if not any(brazil_cell(heading) for heading in headings):
            raise ValueError('a página pública não corresponde à lista BR')
        return parse_table(text, protocol)
    if adapter == 'text':
        values = parse_text(text, protocol)
        if protocol == 'http' and 'proxyspace.pro/country/br/http.txt' in url:
            try:
                values.extend(parse_text(read(url.replace('/http.txt', '/https.txt')), protocol))
            except (OSError, ValueError, subprocess.SubprocessError):
                print('[lista HTTPS indisponível] ProxySpace BR')
        return list(dict.fromkeys(values))
    if adapter in ('lister', 'scrappey', 'proxyo2'):
        column = {'lister': 2, 'scrappey': 2, 'proxyo2': 1}[adapter]
        values = parse_table(text, protocol, country_column=column)
        if adapter == 'lister':
            pages = set()
            base = urlsplit(url)
            for href in re.findall(r'href=["\x27]([^"\x27]+)', limited(text), re.I):
                target = urlsplit(urljoin(url, html.unescape(href)))
                number = parse_qs(target.query).get('page', [''])[0]
                if target.netloc == base.netloc and target.path == base.path and number.isdigit() and 2 <= int(number) <= MAX_PAGES:
                    pages.add(int(number))
            if pages:
                def read_page(number):
                    try:
                        return parse_table(read(urljoin(url, f'?page={number}')), protocol, country_column=column)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        print(f'[página indisponível] ProxyLister BR: {number}')
                        return []
                # Só as páginas realmente ligadas são baixadas, e em ritmo moderado.
                with ThreadPoolExecutor(max_workers=PAGE_WORKERS) as pool:
                    for batch in pool.map(read_page, sorted(pages)):
                        values.extend(batch)
        return list(dict.fromkeys(values))
    if adapter == 'privasto':
        return parse_table(text, protocol, country_column=4, address_column=1)
    if adapter == 'rola':
        return parse_table(text, protocol, country_column=2)
    if adapter != 'world':
        raise ValueError('adaptador de fonte desconhecido')
    candidates = parse_table(text, protocol, country_column=2)
    page_numbers = [int(value) for value in re.findall(r'[?&]page=(\d+)', html.unescape(limited(text)))]
    last_page = min(max(page_numbers, default=1), MAX_PAGES)
    if last_page > 1:
        def read_page(page):
            page_url = urljoin(url, f'?country=BR&page={page}')
            try:
                return parse_table(read(page_url), protocol, country_column=2)
            except (OSError, ValueError, subprocess.SubprocessError):
                print(f'[página indisponível] FreeProxy.World BR: {page}')
                return []
        with ThreadPoolExecutor(max_workers=PAGE_WORKERS) as pool:
            for values in pool.map(read_page, range(2, last_page + 1)):
                candidates.extend(values)
    return list(dict.fromkeys(candidates))


def collect_sites(protocol, cache=None, force=False, origins=None, expand=False, refresh_seconds=300, countries='br'):
    if countries not in WEBSITE_GROUPS:
        raise ValueError('países: use br ou todos')
    definitions = WEBSITES + GLOBAL_WEBSITES if countries == 'todos' else WEBSITES
    if not definitions:
        return []
    raw_cache = {}
    raw_failures = {}
    raw_lock = threading.Lock()
    def read_once(url, data=None):
        key = (url, data)
        with raw_lock:
            if key in raw_failures:
                raise raw_failures[key]
            if key in raw_cache:
                return raw_cache[key]
        try:
            text = read_site(url, data)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            with raw_lock:
                raw_failures[key] = exc
            raise
        with raw_lock:
            raw_cache[key] = text
        return text
    def collect_one(definition):
        name, url, adapter = definition
        def load(selected_protocol):
            # Na busca ampla o mesmo documento serve vários protocolos: baixa uma vez.
            options = {'reader': read_once} if expand else {}
            loader = lambda: fetch_site(url, adapter, selected_protocol, **options)
            return cache.cached(f'site:v3:{url}:{selected_protocol}', loader, ttl=refresh_seconds, force=force) if cache else loader()
        try:
            native = load(protocol)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, subprocess.SubprocessError) as exc:
            print(f'[site indisponível] {name}: {error_label(exc)}')
            native = []
        alternatives = []
        if expand:
            for other in ('http', 'socks4', 'socks5'):
                if other == protocol:
                    continue
                try:
                    alternatives.extend(load(other))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, subprocess.SubprocessError):
                    continue
        native_set = set(native)
        alternatives = list(dict.fromkeys(value for value in alternatives if value not in native_set))
        print(f'[site] {name}: {len(native)} {protocol}' + (f' + {len(alternatives)} com protocolo a confirmar' if expand else ''))
        return name, native, alternatives
    with ThreadPoolExecutor(max_workers=min(len(definitions), 8)) as pool:
        batches = list(pool.map(collect_one, definitions))
    if origins is not None:
        for name, native, alternatives in batches:
            for candidate in native:
                names = origins.setdefault(candidate, [])
                if name not in names:
                    names.append(name)
            for candidate in alternatives:
                label = name + ' (protocolo a confirmar)'
                names = origins.setdefault(candidate, [])
                if label not in names:
                    names.append(label)
    return list(dict.fromkeys([value for name, native, alternatives in batches for value in native] + [value for name, native, alternatives in batches for value in alternatives]))
