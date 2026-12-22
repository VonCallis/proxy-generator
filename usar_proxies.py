"""Exemplo executável: acessa uma URL usando a lista aprovada, sem dependências."""

import argparse
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from fontes_proxy import endpoint
from gerador_proxy import negotiate, positive
from validacao_proxy import Transport, RequestFailure, validate_url


SUPPORTED_PROTOCOLS = ('http', 'socks4', 'socks5')
# Falhas que valem nova tentativa no mesmo endpoint; erros de TLS,
# autenticação e respostas inválidas não melhoram repetindo.
RETRYABLE_REASONS = {
    'timeout', 'erro_rede', 'negociacao_proxy', 'conexao_recusada', 'resposta_incompleta',
}
MAX_BACKOFF_SECONDS = 8
EPILOGO = 'códigos de saída: 0 = resposta exibida/salva; 1 = erro ao gravar a saída; 2 = nenhum endpoint completou a requisição, resposta fora de 2xx ou erro de uso.'


def read_listing(path):
    """Lê uma entrada por linha, ignorando linhas vazias, comentários e repetidas."""
    text = Path(path).read_text(encoding='utf-8-sig')
    entries = []
    for line in text.splitlines():
        value = line.strip()
        if not value or value.startswith('#'):
            continue
        entries.append(value)
    return list(dict.fromkeys(entries))


def backend(value, default_protocol):
    """Converte uma linha da lista em (protocolo, 'host:porta'), com credenciais se houver."""
    scheme = urlsplit(value).scheme if '://' in value else default_protocol
    protocol = 'socks5' if scheme == 'socks5h' else scheme
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ValueError(f'esquema de proxy não suportado: {scheme}')
    address = value.split('://', 1)[1] if '://' in value else value
    return protocol, endpoint(address, protocol).render()


def save(path, body):
    """Grava o corpo em um arquivo novo: nunca sobrescreve e nunca deixa arquivo parcial."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f'o arquivo de saída já existe: {path}')
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    try:
        with temporary.open('wb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return path


def build_parser():
    parser = argparse.ArgumentParser(
        description='Acessa uma URL com um proxy da lista aprovada.',
        epilog=EPILOGO,
    )
    parser.add_argument('--lista', required=True, type=Path, help='arquivo .urls.txt ou TXT de IP:PORTA')
    parser.add_argument('--url', required=True, type=validate_url, help='URL HTTP/HTTPS que será acessada pelo proxy')
    parser.add_argument('--protocolo', choices=SUPPORTED_PROTOCOLS, default='http', help='protocolo quando a lista não contém esquemas (padrão: http)')
    parser.add_argument('--timeout', type=positive, default=15000, help='timeout total em ms (padrão: 15000)')
    parser.add_argument('--tentativas', type=positive, default=3, help='quantos endpoints da lista tentar, em ordem (padrão: 3)')
    parser.add_argument('--repeticoes', type=positive, default=2, help='tentativas por endpoint em falhas de rede (padrão: 2)')
    parser.add_argument('--saida', type=Path, help='salva o corpo da resposta em um arquivo novo')
    return parser


def run(args, entries):
    transport = Transport(negotiate)
    total = min(len(entries), args.tentativas)
    for position, value in enumerate(entries[:args.tentativas], 1):
        try:
            protocol, candidate = backend(value, args.protocolo)
        except ValueError as exc:
            print(f'[ignorado {position}/{total}] {value}: {exc}')
            continue
        shown = candidate.rsplit('@', 1)[-1]
        reply = None
        for attempt in range(args.repeticoes):
            try:
                reply = transport.request(candidate, protocol, args.url, args.timeout)
                break
            except RequestFailure as exc:
                print(f'[falhou {attempt + 1}/{args.repeticoes}] {exc.reason} em {shown}')
                if exc.reason not in RETRYABLE_REASONS:
                    break
                if attempt + 1 < args.repeticoes:
                    time.sleep(min(2 ** attempt, MAX_BACKOFF_SECONDS))
        if reply is None:
            continue
        print(f'HTTP {reply.status} | {len(reply.body)} bytes | {reply.latency_ms:.1f} ms | proxy {shown}')
        if not 200 <= reply.status < 300:
            print('o site não devolveu uma resposta de sucesso.')
            return 2
        if args.saida:
            try:
                save(args.saida, reply.body)
            except OSError as exc:
                print(f'[erro] não foi possível salvar em {args.saida}: {exc}', file=sys.stderr)
                return 1
            print(f'resposta salva em {args.saida.resolve()}')
        else:
            print(reply.body[:1500].decode('utf-8', errors='replace'))
        return 0
    print(f'nenhum dos {total} endpoints tentados conseguiu completar a requisição.')
    if len(entries) > total:
        print(f'[dica] a lista tem {len(entries)} endpoints; use --tentativas {len(entries)} para tentar todos.')
    return 2


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.saida and args.saida.exists():
        parser.error(f'o arquivo de saída já existe: {args.saida}')
    try:
        entries = read_listing(args.lista)
    except (OSError, UnicodeDecodeError) as exc:
        parser.error(f'não foi possível ler a lista: {exc}')
    if not entries:
        print(f'[lista vazia] nenhum proxy encontrado em {args.lista}')
        return 2
    try:
        return run(args, entries)
    except KeyboardInterrupt:
        print('\n[interrompido]')
        return 130


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f'erro: {exc}', file=sys.stderr)
        sys.exit(1)
