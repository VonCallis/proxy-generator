"""Gera arquivos executáveis para um servidor próprio com 3proxy e Docker."""

import argparse
import ipaddress
import json
from pathlib import Path


def generate(host, client, folder):
    if not host or any(character not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for character in host):
        raise ValueError('host deve ser um IPv4 ou hostname')
    client = ipaddress.IPv4Network(client, strict=False)
    if client.prefixlen == 0:
        raise ValueError('informe o IP ou a faixa do cliente, sem usar 0.0.0.0/0')
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    names = ('3proxy.cfg', 'compose.yaml', 'endpoints.json')
    if any((folder / name).exists() for name in names):
        raise FileExistsError('a pasta já contém arquivos de infraestrutura; escolha outra')
    acl = (
        'auth iponly\n'
        'deny * * 0.0.0.0/8,10.0.0.0/8,100.64.0.0/10,127.0.0.0/8,169.254.0.0/16,172.16.0.0/12,192.168.0.0/16,224.0.0.0/4,240.0.0.0/4\n'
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
    manifest = [{'protocol': protocol, 'host': host, 'port': 3128 if protocol == 'http' else 1080} for protocol in ('http', 'socks4', 'socks5')]
    for name, content in zip(names, (config, compose, json.dumps(manifest, indent=2))):
        with (folder / name).open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(content)


def main():
    parser = argparse.ArgumentParser(description='Gera a configuração de um servidor HTTP/SOCKS próprio com 3proxy.')
    parser.add_argument('--host', required=True, help='IPv4 ou hostname público do servidor')
    parser.add_argument('--cliente', required=True, help='IPv4/CIDR público do cliente que poderá conectar')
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
