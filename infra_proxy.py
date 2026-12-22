"""Gera arquivos executáveis para um servidor próprio com 3proxy e Docker."""

import argparse
import ipaddress
import json
from pathlib import Path
import re


HOST_PATTERN = re.compile(
    r'(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
)
PRIVATE_TARGETS = '0.0.0.0/8,10.0.0.0/8,100.64.0.0/10,127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.168.0.0/16,224.0.0.0/4,240.0.0.0/4'
ARTIFACTS = ('3proxy.cfg', 'compose.yaml', 'endpoints.json')


def server_host(host):
    """Valida o host do servidor: IPv4 literal ou hostname DNS utilizável."""
    if not isinstance(host, str):
        raise ValueError('host deve ser um IPv4 ou hostname')
    host = host.strip()
    if not host or len(host) > 253:
        raise ValueError('host deve ser um IPv4 ou hostname')
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        pass
    if re.fullmatch(r'[0-9.]+', host) or not HOST_PATTERN.fullmatch(host):
        raise ValueError('host deve ser um IPv4 ou hostname')
    return host.lower()


def client_network(client):
    """Aceita IPv4 isolado ou faixa CIDR; 0.0.0.0/0 liberaria a internet inteira."""
    if isinstance(client, ipaddress.IPv4Network):
        network = client
    else:
        if not isinstance(client, (str, ipaddress.IPv4Address)):
            raise ValueError('informe o IP ou a faixa do cliente, sem usar 0.0.0.0/0')
        text = str(client).strip()
        if not text:
            raise ValueError('informe o IP ou a faixa do cliente, sem usar 0.0.0.0/0')
        try:
            network = ipaddress.IPv4Network(text, strict=False)
        except ValueError as exc:
            raise ValueError('faixa do cliente inválida: use IPv4 ou CIDR, como 203.0.113.7/32') from exc
    if network.prefixlen == 0:
        raise ValueError('informe o IP ou a faixa do cliente, sem usar 0.0.0.0/0')
    return network


def manifest_entries(host):
    """Endpoints que o gerador consome em --infra-manifest."""
    return [{'protocol': protocol, 'host': host, 'port': 3128 if protocol == 'http' else 1080} for protocol in ('http', 'socks4', 'socks5')]


def generate(host, client, folder):
    host = server_host(host)
    client = client_network(client)
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OSError(f'não foi possível criar a pasta de saída: {folder}') from exc
    if any((folder / name).exists() for name in ARTIFACTS):
        raise FileExistsError('a pasta já contém arquivos de infraestrutura; escolha outra')
    acl = (
        'auth iponly\n'
        f'deny * * {PRIVATE_TARGETS}\n'
        f'allow * {client} * 443\n'
        'deny *\n'
    )
    config = 'log\nnserver 1.1.1.1\nnserver 8.8.8.8\nnscache 65536\n' + acl + 'proxy -p3128\nflush\n' + acl + 'socks -p1080\n'
    compose = (
        'services:\n'
        '  proxy:\n'
        '    image: 3proxy/3proxy:lts\n'
        '    restart: unless-stopped\n'
        '    read_only: true\n'
        '    security_opt:\n'
        '      - no-new-privileges:true\n'
        '    ports:\n'
        '      - "3128:3128"\n'
        '      - "1080:1080"\n'
        '    volumes:\n'
        '      - ./3proxy.cfg:/etc/3proxy/3proxy.cfg:ro\n'
    )
    contents = (config, compose, json.dumps(manifest_entries(host), indent=2) + '\n')
    created = []
    try:
        for name, content in zip(ARTIFACTS, contents):
            # 'x' garante que nada existente é sobrescrito.
            with (folder / name).open('x', encoding='utf-8', newline='\n') as stream:
                created.append(folder / name)
                stream.write(content)
    except OSError:
        # Uma falha no meio não pode deixar a pasta travada para a próxima tentativa.
        for path in created:
            path.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description='Gera a configuração de um servidor HTTP/SOCKS próprio com 3proxy.')
    parser.add_argument('--host', required=True, help='IPv4 ou hostname público do servidor')
    parser.add_argument('--cliente', required=True, help='IPv4/CIDR do cliente que poderá conectar')
    parser.add_argument('--saida', type=Path, default=Path('infra_gerada'))
    args = parser.parse_args()
    try:
        generate(args.host, args.cliente, args.saida)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f'arquivos gerados em {args.saida.resolve()}')
    print('copie a pasta para o servidor e execute nela: docker compose up -d')
    print('no gerador: --infra-manifest caminho/endpoints.json')


if __name__ == '__main__':
    main()
