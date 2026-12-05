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

from fontes_proxy import public_ipv4, endpoint, api_candidates


WEBSITES = (
    ('Spys.one BR', 'https://spys.one/free-proxy-list/BR/', 'spys'),
    ('FreeProxy.World BR', 'https://www.freeproxy.world/?country=BR', 'world'),
    # This is the public snapshot used by /assets/js/free-proxy.js on Proxy5.
    ('Proxy5 BR', 'https://proxy5.net/assets/data/free-proxies.json', 'proxy5'),
    ('ProxySpace BR', 'https://proxyspace.pro/country/br/{protocol}.txt', 'text'),
    ('ProxyScrape BR', 'https://api.proxyscrape.com/v2/?request=getproxies&protocol={protocol}&timeout=10000&country=BR&ssl=all&anonymity=all', 'text'),
    ('ProxyLister BR', 'https://proxylister.com/free-proxies/country/brazil', 'lister'),
    ('Scrappey BR', 'https://scrappey.com/tools/free-proxy-lists/country/br', 'scrappey'),
    ('proxyo2 BR', 'https://proxyo2.com/countries/BR', 'proxyo2'),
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
)


def plain(value):
    value = re.sub(r'<script\b.*?</script>', '', value, flags=re.S | re.I)
    return html.unescape(re.sub('<[^>]+>', ' ', value)).strip()


def matches_protocol(value, protocol):
    advertised = set(re.findall(r'\b(?:https?|socks[45])\b', value.lower()))
    return protocol in advertised or (protocol == 'http' and 'https' in advertised)


def brazil_cell(value):
    return bool(re.search(r'\b(?:BR|Brazil|Brasil)\b', plain(value), re.I) or re.search(r'(?:alt|title)=["\x27][^"\x27]*Brazil|\bbr\.(?:png|svg)\b', value, re.I))


def parse_text(body, protocol):
    values = []
    for line in body.splitlines():
        try:
            item = endpoint(line, protocol)
            if public_ipv4(item.host):
                values.append(item.render())
        except ValueError:
            continue
    return list(dict.fromkeys(values))


def parse_table(body, protocol, country_column=None, address_column=0):
    candidates = []
    for attrs, row in re.findall(r'<tr\b([^>]*)>(.*?)</tr>', body, re.S | re.I):
        country = re.search(r'data-cc=["\x27]([A-Za-z]{2})["\x27]', attrs, re.I)
        if country and country[1].upper() != 'BR':
            continue
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 3 or address_column >= len(cells):
            continue
        if country_column is not None and (country_column >= len(cells) or not brazil_cell(cells[country_column])):
            continue
        address = re.sub(r'\s+', '', plain(cells[address_column]))
        combined = re.fullmatch(r'((?:\d{1,3}\.){3}\d{1,3}):(\d+)', address)
        if combined:
            ip, port = combined.groups()
            advertised = cells[address_column+1:]
        else:
            if address_column + 1 >= len(cells):
                continue
            ip, port = address, plain(cells[address_column+1])
            advertised = cells[address_column+2:]
        if public_ipv4(ip) and port.isdigit() and 1 <= int(port) <= 65535 and matches_protocol(' '.join(plain(cell) for cell in advertised), protocol):
            candidates.append(f'{ip}:{int(port)}')
    return list(dict.fromkeys(candidates))


def parse_country_json(payload, protocol):
    if not isinstance(payload, dict) or not isinstance(payload.get('proxies', []), list):
        raise ValueError('lista JSON de proxies inválida')
    candidates = []
    for row in payload.get('proxies', []):
        if not isinstance(row, dict) or str(row.get('country_code', '')).upper() != 'BR':
            continue
        advertised = row.get('protocol', row.get('protocols', []))
        if isinstance(advertised, list):
            advertised = ' '.join(str(value) for value in advertised)
        if not isinstance(advertised, str) or not matches_protocol(advertised, protocol):
            continue
        candidates.extend(parse_text(f'{row.get("ip", "")}:{row.get("port", "")}', protocol))
    return list(dict.fromkeys(candidates))


def parse_geo_json(payload, protocol, country='BR'):
    if not isinstance(payload, (dict, list)):
        raise ValueError('feed de geolocalização inválido')
    rows = payload if isinstance(payload, list) else payload.get('data', [])
    if not isinstance(rows, list):
        raise ValueError('feed de geolocalização inválido')
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_country = row.get('country')
        if row_country is None:
            geo = row.get('geolocation') or {}
            record = geo.get('country') if isinstance(geo, dict) else None
            row_country = record.get('iso_code') if isinstance(record, dict) else None
        if country is not None and row_country != country:
            continue
        normalized = dict(row)
        protocols = row.get('protocols', row.get('protocol', []))
        if isinstance(protocols, str):
            protocols = [protocols]
        if not isinstance(protocols, list):
            continue
        normalized['protocols'] = ['http' if str(value).lower() == 'https' else str(value).lower() for value in protocols]
        selected.append(normalized)
    return parse_text('\n'.join(api_candidates(selected, protocol)), protocol)


def small_sum(expression):
    expression = re.sub(r'\s+', '', expression)
    if len(expression) > 64 or not re.fullmatch(r'[+-]?\d+(?:[+-]\d+)*', expression):
        raise ValueError('expressão de substring inválida')
    return sum(int(value) for value in re.findall(r'[+-]?\d+', expression))


def decode_nova_script(script):
    # Recognize the feed's string transforms; never evaluate downloaded code.
    patterns = (
        r'(?P<substring>["\x27](?P<value>[A-Za-z0-9.]+)["\x27]\.substring\(\s*(?P<start>[0-9+\-\s]+)\s*,\s*(?P<end>[0-9+\-\s]+)\s*\))',
        r'(?P<reverse>["\x27](?P<reversed>[0-9.]+)["\x27]\.split\(["\x27]["\x27]\)\.reverse\(\)\.join\(["\x27]["\x27]\))',
        r'(?P<base64>atob\(["\x27](?P<encoded>[A-Za-z0-9+/=]+)["\x27]\))',
        r'(?P<charcodes>\[(?P<codes>[0-9,\s]+)\]\.map\(\(code\)\s*=>\s*String\.fromCharCode\(code(?P<operator>[+-])(?P<offset>\d+)\)\)\.join\(["\x27]["\x27]\))',
        r'(?P<literal>(?<=concat\()["\x27](?P<digits>[0-9.]+)["\x27](?=\)))',
    )
    matcher = re.compile('|'.join(patterns))
    decoded = []
    for match in matcher.finditer(script):
        if match['substring']:
            value = match['value']
            first, last = sorted((max(0, min(len(value), small_sum(match['start']))), max(0, min(len(value), small_sum(match['end'])))))
            decoded.append(value[first:last])
        elif match['reverse']:
            decoded.append(match['reversed'][::-1])
        elif match['base64']:
            decoded.append(base64.b64decode(match['encoded'], validate=True).decode('ascii'))
        elif match['charcodes']:
            offset = int(match['offset']) * (1 if match['operator'] == '+' else -1)
            decoded.append(''.join(chr(int(value.strip()) + offset) for value in match['codes'].split(',')))
        else:
            decoded.append(match['digits'])
    residual = matcher.sub('X', script.strip().rstrip(';')).replace('document.write', '').replace('.concat', '')
    if not decoded:
        literal = re.fullmatch(r'document\.write\(["\x27]([0-9.]+)["\x27]\);?', script.strip())
        return literal[1] if literal else ''
    if not re.fullmatch(r'[X().+\s]+', residual):
        return ''
    return ''.join(decoded)


def parse_nova(body, protocol):
    # This feed has no protocol column; enqueue its endpoints for HTTP testing.
    if protocol != 'http':
        return []
    candidates = []
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', body, re.S | re.I):
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 6 or not brazil_cell(cells[5]):
            continue
        try:
            scripts = re.findall(r'<script\b[^>]*>(.*?)</script>', cells[0], re.S | re.I)
            ip = decode_nova_script(scripts[0]) if scripts else plain(cells[0])
            candidates.extend(parse_text(f'{ip}:{plain(cells[1])}', protocol))
        except (ValueError, UnicodeError, OverflowError):
            continue
    return list(dict.fromkeys(candidates))


def base_token(number, radix):
    digits = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
    result = ''
    while number:
        number, digit = divmod(number, radix)
        result = digits[digit] + result
    return result or '0'


def unpack_assignments(body):
    programs = re.findall(r'<script\b[^>]*>(.*?)</script>', body, re.S | re.I)
    variables = {}
    for program in programs:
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
            if any(not re.fullmatch(r'(?:\d+|[A-Za-z_$][\w$]*)', value) for value in operands):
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
        try:
            digits = [(int(a) if a.isdigit() else variables[a]) ^ (int(b) if b.isdigit() else variables[b]) for a, b in pairs]
        except KeyError:
            continue
        if not digits or len(digits) > 5 or any(not 0 <= digit <= 9 for digit in digits):
            continue
        port = int(''.join(str(digit) for digit in digits))
        if 1 <= port <= 65535:
            candidates.append(f'{address[0]}:{port}')
    return list(dict.fromkeys(candidates))


def parse_proxy5(payload, protocol):
    candidates = []
    for row in payload.get('results', []):
        if not isinstance(row, dict) or row.get('country_code', '').upper() != 'BR' or row.get('is_working') is False:
            continue
        ip = row.get('ip_address', '')
        protocols = row.get('protocols', [])
        if isinstance(protocols, str):
            protocols = [protocols]
        try:
            port = int(row.get('port', 0))
            if public_ipv4(ip) and 1 <= port <= 65535 and matches_protocol(' '.join(protocols), protocol):
                candidates.append(f'{ip}:{port}')
        except (ValueError, TypeError):
            continue
    return list(dict.fromkeys(candidates))


def read_site(url, data=None):
    request = urllib.request.Request(url, data=data, headers={'User-Agent': 'Mozilla/5.0', 'Cache-Control': 'no-cache'})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            body = response.read(24_000_001)
    except urllib.error.HTTPError as exc:
        # Some public endpoints reject urllib while supporting the OS HTTP client.
        curl = shutil.which('curl.exe') or shutil.which('curl')
        if exc.code not in (403, 406) or not curl:
            raise
        command = [curl, '--fail', '--silent', '--show-error', '--location', '--max-redirs', '3', '--max-time', '25', '--max-filesize', '24000000', '--url', url]
        if data is not None:
            command.extend(['--data-raw', data.decode('ascii')])
        result = subprocess.run(command, capture_output=True, timeout=30)
        if result.returncode:
            raise OSError('o cliente HTTP alternativo também falhou') from exc
        body = result.stdout
    if len(body) > 24_000_000:
        raise ValueError('resposta do site excede 24 MB')
    return body.decode('utf-8', errors='replace')


def fetch_site(url, adapter, protocol, reader=None):
    read = reader or read_site
    if adapter == 'nova' and protocol != 'http':
        return []
    url = url.replace('{protocol}', protocol)
    form = urlencode({'xx00': '', 'xpp': '5', 'xf1': '0', 'xf2': '0', 'xf4': '0', 'xf5': '0'}).encode('ascii') if adapter == 'spys' else None
    text = read(url, form)
    if adapter == 'spys':
        return parse_spys(text, protocol)
    if adapter == 'proxy5':
        return parse_proxy5(json.loads(text), protocol)
    if adapter == 'country_json':
        return parse_country_json(json.loads(text), protocol)
    if adapter == 'geo_json':
        return parse_geo_json(json.loads(text), protocol)
    if adapter == 'global_geo_json':
        return parse_geo_json(json.loads(text), protocol, country=None)
    if adapter == 'nova':
        return parse_nova(text, protocol)
    if adapter == 'databay':
        headings = re.findall(r'<h1\b[^>]*>(.*?)</h1>', text, re.S | re.I)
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
            for href in re.findall(r'href=["\x27]([^"\x27]+)', text, re.I):
                target = urlsplit(urljoin(url, html.unescape(href)))
                number = parse_qs(target.query).get('page', [''])[0]
                if target.netloc == base.netloc and target.path == base.path and number.isdigit() and 2 <= int(number) <= 20:
                    pages.add(int(number))
            if pages:
                def read_page(number):
                    try:
                        return parse_table(read(urljoin(url, f'?page={number}')), protocol, country_column=column)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        print(f'[página indisponível] ProxyLister BR: {number}')
                        return []
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for batch in pool.map(read_page, range(2, max(pages)+1)):
                        values.extend(batch)
        return list(dict.fromkeys(values))
    if adapter == 'privasto':
        return parse_table(text, protocol, country_column=4, address_column=1)
    if adapter == 'rola':
        return parse_table(text, protocol, country_column=2)
    if adapter != 'world':
        raise ValueError('adaptador de fonte desconhecido')
    candidates = parse_table(text, protocol, country_column=2)
    page_numbers = [int(value) for value in re.findall(r'[?&]page=(\d+)', html.unescape(text))]
    last_page = min(max(page_numbers, default=1), 20)
    if last_page > 1:
        def read_page(page):
            page_url = urljoin(url, f'?country=BR&page={page}')
            try:
                return parse_table(read(page_url), protocol, country_column=2)
            except (OSError, ValueError, subprocess.SubprocessError):
                print(f'[página indisponível] FreeProxy.World BR: {page}')
                return []
        with ThreadPoolExecutor(max_workers=4) as pool:
            for values in pool.map(read_page, range(2, last_page + 1)):
                candidates.extend(values)
    return list(dict.fromkeys(candidates))


def collect_sites(protocol, cache=None, force=False, origins=None, expand=False, refresh_seconds=300, countries='br'):
    if countries not in ('br', 'todos'):
        raise ValueError('países: use br ou todos')
    definitions = WEBSITES + GLOBAL_WEBSITES if countries == 'todos' else WEBSITES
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
            options = {'reader': read_once} if expand else {}
            loader = lambda: fetch_site(url, adapter, selected_protocol, **options)
            return cache.cached(f'site:v3:{url}:{selected_protocol}', loader, ttl=refresh_seconds, force=force) if cache else loader()
        try:
            native = load(protocol)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print(f'[site indisponível] {name}: {type(exc).__name__}')
            native = []
        alternatives = []
        if expand:
            for other in ('http', 'socks4', 'socks5'):
                if other == protocol:
                    continue
                try:
                    alternatives.extend(load(other))
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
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
