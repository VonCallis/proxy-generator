"""Exemplo executável: acessa uma URL usando a lista aprovada, sem dependências."""

import argparse
import time
from pathlib import Path
from urllib.parse import urlsplit

from fontes_proxy import endpoint
from gerador_proxy import negotiate, positive
from validacao_proxy import Transport, RequestFailure, validate_url


def main():
    parser = argparse.ArgumentParser(description='Acessa uma URL com um proxy da lista aprovada.')
    parser.add_argument('--lista', required=True, type=Path, help='arquivo .urls.txt ou TXT de IP:PORTA')
    parser.add_argument('--url', required=True, type=validate_url)
    parser.add_argument('--protocolo', choices=('http', 'socks4', 'socks5'), default='http', help='protocolo quando a lista não contém esquemas')
    parser.add_argument('--timeout', type=positive, default=15000, help='timeout total em ms (padrão: 15000)')
    parser.add_argument('--tentativas', type=positive, default=3, help='quantos endpoints tentar em caso de falha de conexão')
    parser.add_argument('--repeticoes', type=positive, default=2, help='tentativas por endpoint em falhas de rede (padrão: 2)')
    parser.add_argument('--saida', type=Path, help='salva o corpo da resposta em um arquivo novo')
    args = parser.parse_args()
    if args.saida and args.saida.exists():
        parser.error('o arquivo de saída já existe')
    try:
        entries = list(dict.fromkeys(line.strip() for line in args.lista.read_text(encoding='utf-8-sig').splitlines() if line.strip()))
    except OSError as exc:
        parser.error(str(exc))
    transport = Transport(negotiate)
    for value in entries[:args.tentativas]:
        scheme = urlsplit(value).scheme if '://' in value else args.protocolo
        protocol = 'socks5' if scheme == 'socks5h' else scheme
        if protocol not in ('http', 'socks4', 'socks5'):
            print('[ignorado] esquema de proxy não suportado')
            continue
        if scheme == 'socks5h':
            value = 'socks5://' + value.split('://', 1)[1]
        try:
            candidate = endpoint(value, protocol).render()
        except ValueError:
            print('[ignorado] endpoint inválido')
            continue
        reply = None
        for attempt in range(args.repeticoes):
            try:
                reply = transport.request(candidate, protocol, args.url, args.timeout)
                break
            except RequestFailure as exc:
                print(f'[falhou {attempt+1}/{args.repeticoes}] {exc.reason}')
                if exc.reason not in ('timeout', 'erro_rede', 'negociacao_proxy', 'conexao_recusada'):
                    break
                if attempt + 1 < args.repeticoes:
                    time.sleep(min(2 ** attempt, 8))
        else:
            continue
        if reply is None:
            continue
        print(f'HTTP {reply.status} | {len(reply.body)} bytes | {reply.latency_ms:.1f} ms | proxy {candidate.rsplit("@", 1)[-1]}')
        if not 200 <= reply.status < 300:
            print('o site não devolveu uma resposta de sucesso.')
            return 2
        if args.saida:
            args.saida.parent.mkdir(parents=True, exist_ok=True)
            with args.saida.open('xb') as stream:
                stream.write(reply.body)
            print(f'resposta salva em {args.saida.resolve()}')
        else:
            print(reply.body[:1500].decode('utf-8', errors='replace'))
        return 0
    print('nenhum dos endpoints tentados conseguiu completar a requisição.')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
