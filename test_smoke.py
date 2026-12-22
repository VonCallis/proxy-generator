"""Testes de fumaça / integração da CLI e das fontes de exemplo.

Todos rodam offline (nenhuma conexão de rede) e são rápidos.

    python -m unittest test_smoke -v
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parent
GERADOR = RAIZ / 'gerador_proxy.py'
INTERFACE = RAIZ / 'ares_proxy.py'
CONFIG_EXEMPLO = RAIZ / 'fontes.exemplo.json'

# PYTHONUTF8 garante mensagens acentuadas legíveis quando a saída é capturada.
AMBIENTE = {
    **os.environ,
    'PYTHONUTF8': '1',
    'PYTHONIOENCODING': 'utf-8',
    'PYTHONDONTWRITEBYTECODE': '1',
}


def executar(*argumentos, timeout=90):
    """Roda um script do projeto com o mesmo interpretador dos testes."""
    return subprocess.run(
        [sys.executable, *(str(valor) for valor in argumentos)],
        cwd=RAIZ,
        env=AMBIENTE,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )


class AjudaDaClITests(unittest.TestCase):
    def test_gerador_help_sai_com_zero_e_mostra_opcoes_chave(self):
        resultado = executar(GERADOR, '--help')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('usage: gerador_proxy.py', resultado.stdout)
        for opcao in (
            '--protocolo', '--latencia', '--quantidade', '--conexoes', '--confirmacoes',
            '--saida', '--modo', '--entrada', '--fonte', '--api-url', '--config',
            '--historico', '--estado', '--paises', '--busca', '--alvo', '--contem',
            '--max-corpo', '--permitir-saida-repetida', '--uma-rodada',
        ):
            self.assertIn(opcao, resultado.stdout, f'opção ausente no --help: {opcao}')

    @unittest.skipUnless(INTERFACE.is_file(), 'ares_proxy.py não existe neste checkout')
    def test_interface_engine_help_sai_com_zero(self):
        codigo = INTERFACE.read_text(encoding='utf-8', errors='replace')
        if '--engine' not in codigo:
            self.skipTest('ares_proxy.py não tem o modo --engine')

        resultado = executar(INTERFACE, '--engine', '--help')
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn('usage: gerador_proxy', resultado.stdout)


class ValidacaoDeArgumentosTests(unittest.TestCase):
    """Todo erro de argumento acontece antes de qualquer acesso à rede."""

    def test_contem_sem_alvo_e_rejeitado(self):
        resultado = executar(GERADOR, '--contem', 'OK')
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('--contem exige --alvo', resultado.stderr)

    def test_protocolo_invalido_e_rejeitado(self):
        resultado = executar(GERADOR, '--protocolo', 'ftp')
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('--protocolo', resultado.stderr)

    def test_confirmacoes_abaixo_de_dois_e_rejeitado(self):
        resultado = executar(
            GERADOR, '--protocolo', 'http', '--latencia', '1000', '--quantidade', '1',
            '--confirmacoes', '1', '--sem-historico', '--uma-rodada',
        )
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('confirm', resultado.stderr)

    def test_modo_arquivos_sem_arquivo_existente_e_rejeitado(self):
        with tempfile.TemporaryDirectory() as pasta:
            faltando = Path(pasta) / 'nao-existe.txt'
            resultado = executar(
                GERADOR, '--modo', 'arquivos', '--entrada', faltando,
                '--protocolo', 'http', '--latencia', '1000', '--quantidade', '1',
                '--sem-historico',
            )
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('arquivo de candidatos', resultado.stderr)

    def test_saida_existente_nao_e_sobrescrita(self):
        with tempfile.TemporaryDirectory() as pasta:
            candidatos = Path(pasta) / 'candidatos.txt'
            candidatos.write_text('93.184.216.34:8080\n', encoding='utf-8')
            saida = Path(pasta) / 'saida.txt'
            saida.write_text('conteudo anterior\n', encoding='utf-8')
            resultado = executar(
                GERADOR, '--protocolo', 'http', '--modo', 'arquivos', '--entrada', candidatos,
                '--latencia', '1000', '--quantidade', '1', '--saida', saida,
                '--sem-historico', '--uma-rodada',
            )
            self.assertEqual(saida.read_text(encoding='utf-8'), 'conteudo anterior\n')
        self.assertEqual(resultado.returncode, 2)
        self.assertIn('existe', resultado.stderr)


class ConfigExemploTest(unittest.TestCase):
    def test_config_exemplo_e_json_valido(self):
        dados = json.loads(CONFIG_EXEMPLO.read_text(encoding='utf-8'))
        self.assertIsInstance(dados, dict)
        self.assertLessEqual(set(dados), {'apis', 'hosts', 'infra_manifests'})
        self.assertIsInstance(dados['apis'], list)
        self.assertTrue(dados['apis'], 'o exemplo precisa de pelo menos uma API')

    def test_config_exemplo_passa_no_parser_do_fontes_proxy(self):
        import fontes_proxy as sources

        config = sources.load_config(CONFIG_EXEMPLO)
        self.assertIn('apis', config)
        self.assertIsInstance(config.get('hosts', []), list)
        self.assertIsInstance(config.get('infra_manifests', []), list)

    def test_config_exemplo_demonstra_os_recursos_suportados(self):
        apis = json.loads(CONFIG_EXEMPLO.read_text(encoding='utf-8'))['apis']
        formatos = {api.get('format', 'text') for api in apis}
        self.assertLessEqual(formatos, {'text', 'json', 'auto'})
        self.assertIn('text', formatos)
        self.assertIn('json', formatos)
        # o marcador {protocol} é obrigatório no fluxo real (fetch_api substitui)
        self.assertTrue(any('{protocol}' in api['url'] for api in apis))
        # data_field, headers fixos e headers vindos de variável de ambiente
        self.assertTrue(any(api.get('data_field') for api in apis))
        self.assertTrue(any(api.get('headers') for api in apis))
        self.assertTrue(any(api.get('headers_env') for api in apis))
        for api in apis:
            url = api['url']
            self.assertTrue(url.startswith(('http://', 'https://')), url)

    def test_marcador_protocol_e_substituido(self):
        import fontes_proxy as sources

        definicao = {'name': 'teste', 'url': 'https://exemplo.test/{protocol}', 'format': 'text'}
        vistos = []

        def falso_urlopen(request, timeout=None):
            vistos.append(request.full_url)
            raise OSError('offline: sem rede neste teste')

        with patch.object(sources.urllib.request, 'urlopen', side_effect=falso_urlopen):
            with self.assertRaises(OSError):
                sources.fetch_api(definicao, 'socks5')
        self.assertEqual(vistos, ['https://exemplo.test/socks5'])


class ModoArquivosOfflineTests(unittest.TestCase):
    """Execução completa da CLI em modo arquivos, com validador falso (sem rede)."""

    def test_uma_rodada_salva_e_exporta_sem_rede(self):
        import gerador_proxy
        from validacao_proxy import ValidationResult

        class ValidadorFalso:
            direct_ips = {'203.0.113.7', '9.9.9.9'}

            def __call__(self, candidate, protocol, max_ms, target_ip=None):
                return ValidationResult(
                    ok=True,
                    latency_ms=110.0,
                    exit_ip='1.1.1.1',
                    identity_services=['www.cloudflare.com'],
                )

        with tempfile.TemporaryDirectory() as pasta:
            candidatos = Path(pasta) / 'candidatos.txt'
            candidatos.write_text('user:pw@9.9.9.9:80\n93.184.216.34:8080\n8.8.8.8:3128\n', encoding='utf-8')
            saida = Path(pasta) / 'saida.txt'
            estado = Path(pasta) / 'estado.sqlite3'
            argv = [
                'gerador_proxy.py', '--protocolo', 'http', '--modo', 'arquivos',
                '--entrada', str(candidatos), '--latencia', '1000', '--quantidade', '1',
                '--conexoes', '2', '--confirmacoes', '2', '--saida', str(saida),
                '--estado', str(estado), '--sem-historico', '--uma-rodada',
            ]
            with patch.object(sys, 'argv', argv), \
                    patch.object(gerador_proxy, 'make_validator', lambda options: ValidadorFalso()), \
                    redirect_stdout(io.StringIO()) as saida_padrao:
                codigo = gerador_proxy.main()

            self.assertEqual(codigo, 0, saida_padrao.getvalue()[-2000:])

            # TXT: um endpoint por linha
            linhas = saida.read_text(encoding='utf-8').split()
            self.assertEqual(len(linhas), 1)
            self.assertIn(linhas[0], ('93.184.216.34:8080', '8.8.8.8:3128'))

            # relatórios irmãos criados pelo ReportBundle
            relatorio = json.loads(saida.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertNotIn('direct_ips', relatorio['context'])
            for arquivo in Path(pasta).glob('saida.*'):
                for direto in ValidadorFalso.direct_ips:
                    self.assertNotIn(direto.encode(), arquivo.read_bytes(), arquivo.name)
            self.assertEqual(relatorio['context']['last_pool']['eligible'], 2)
            self.assertEqual(relatorio['approved'][0]['exit_ip'], '1.1.1.1')
            self.assertEqual(relatorio['saved'], 1)
            self.assertEqual(len(relatorio['approved']), 1)
            self.assertEqual(relatorio['context']['protocol'], 'http')
            self.assertGreaterEqual(relatorio['tested'], 1)

            csv_texto = saida.with_suffix('.csv').read_text(encoding='utf-8-sig')
            self.assertIn('proxy_url', csv_texto.splitlines()[0])

            urls = saida.with_suffix('.urls.txt').read_text(encoding='utf-8').split()
            self.assertEqual(urls, [f'http://{linhas[0]}'])

            diagnostico = saida.with_suffix('.diagnostico.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertTrue(diagnostico)
            evento = json.loads(diagnostico[0])
            self.assertIn('proxy', evento)
            self.assertIn('selected', evento)


if __name__ == '__main__':
    unittest.main()
