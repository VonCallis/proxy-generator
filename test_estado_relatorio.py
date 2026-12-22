import contextlib
import csv
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import call, patch

from estado_proxy import SourceState
from relatorio_proxy import CSV_COLUMNS, ReportBundle, proxy_url, write_atomic
from validacao_proxy import Reply, RequestFailure, ValidationResult
import usar_proxies


URL = 'https://example.com/'


class EstadoTests(unittest.TestCase):
    def test_wal_timeout_e_versao_do_schema_sao_configurados(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sub' / 'estado.sqlite3'
            with SourceState(path) as state:
                self.assertEqual(state.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
                self.assertEqual(state.db.execute('PRAGMA busy_timeout').fetchone()[0], 30000)
                self.assertEqual(state.db.execute('PRAGMA user_version').fetchone()[0], 2)
            self.assertTrue(path.is_file())

    def test_registro_confirmado_no_fechamento_e_fechamento_idempotente(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'estado.sqlite3'
            state = SourceState(path)
            state.record('http', '8.8.8.8:80', 30, approved=True)
            state.close()
            state.close()
            with SourceState(path) as reopened:
                row = reopened.db.execute('SELECT ever_approved, latency FROM attempts').fetchone()
                self.assertEqual(row, (1, 30.0))
                self.assertEqual(reopened.prune(), 0)

    def test_migracao_legada_e_idempotente_entre_reaberturas(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legado.sqlite3'
            connection = sqlite3.connect(path)
            connection.execute('CREATE TABLE attempts (protocol TEXT, endpoint TEXT, tested_at REAL, latency REAL, PRIMARY KEY(protocol, endpoint))')
            connection.executemany('INSERT INTO attempts VALUES (?,?,?,?)', [
                ('http', '8.8.8.8:80', 1000, None),
                ('http', '9.9.9.9:80', 1000, 120),
            ])
            connection.commit()
            connection.close()
            with SourceState(path) as state:
                columns = {row[1] for row in state.db.execute('PRAGMA table_info(attempts)')}
                self.assertTrue({'reason', 'ever_approved', 'failures'} <= columns)
                rows = dict(state.db.execute('SELECT endpoint, (reason || "/" || ever_approved || "/" || failures) FROM attempts'))
                self.assertEqual(rows, {'8.8.8.8:80': 'legado_temporario/0/1', '9.9.9.9:80': 'aprovado_legado/1/0'})
                self.assertIsNotNone(state.db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name='attempts_ever_approved'"
                ).fetchone())
            # Reabrir não repete a conversão nem falha por coluna duplicada.
            with SourceState(path) as state:
                rows = dict(state.db.execute('SELECT endpoint, (reason || "/" || failures) FROM attempts'))
                self.assertEqual(rows, {'8.8.8.8:80': 'legado_temporario/1', '9.9.9.9:80': 'aprovado_legado/0'})
                state.record('http', '8.8.8.8:80', 40, approved=True)
            with SourceState(path) as state:
                row = state.db.execute("SELECT reason, ever_approved, latency, failures FROM attempts WHERE endpoint='8.8.8.8:80'").fetchone()
                self.assertEqual(row, ('aprovado', 1, 40.0, 0))

    def test_banco_corrompido_e_movido_e_recriado_sem_abortar(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'estado.sqlite3'
            original = b'isto nao e um banco sqlite valido' * 40
            path.write_bytes(original)
            with patch('builtins.print') as printed:
                state = SourceState(path)
            try:
                state.record('http', '9.9.9.9:80', 25, approved=True)
                self.assertTrue(any('corrompido' in str(item.args[0]) for item in printed.call_args_list if item.args))
            finally:
                state.close()
            backups = list(Path(folder).glob('estado.sqlite3.corrompido_*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)
            with SourceState(path) as reopened:
                self.assertEqual(reopened.db.execute('SELECT count(*) FROM attempts').fetchone()[0], 1)

    def test_limpeza_descarta_tentativas_antigas_e_preserva_aprovados(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                with patch('estado_proxy.time.time', return_value=1_000_000):
                    state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
                    state.record('http', '9.9.9.9:80', 20, approved=True)
                state.flush()
                self.assertEqual(state.prune(now=1_000_000 + 46 * 86400), 1)
                endpoints = {row[0] for row in state.db.execute('SELECT endpoint FROM attempts')}
                self.assertEqual(endpoints, {'9.9.9.9:80'})

    def test_limpeza_automatica_acontece_no_primeiro_registro(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                state.db.executemany(
                    'INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures) VALUES (?,?,?,?,?,?,?)',
                    [('http', '1.1.1.1:80', 1, None, 'timeout', 0, 1), ('http', '2.2.2.2:80', 1, 10, 'aprovado', 1, 0)],
                )
                state.db.commit()
                state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
                endpoints = {row[0] for row in state.db.execute('SELECT endpoint FROM attempts')}
                self.assertEqual(endpoints, {'2.2.2.2:80', '8.8.8.8:80'})

    def test_limpeza_pode_ser_desativada_e_remove_snapshots_abandonados(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3', retention_days=None, snapshot_days=None) as state:
                state.db.execute(
                    'INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures) VALUES (?,?,?,?,?,?,?)',
                    ('http', '1.1.1.1:80', 1, None, 'timeout', 0, 1),
                )
                state.db.commit()
                state.record('http', '8.8.8.8:80', None, reason='timeout', approved=False)
                self.assertEqual(state.db.execute('SELECT count(*) FROM attempts').fetchone()[0], 2)
                self.assertEqual(state.prune(), 0)
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                state.cached('fonte', lambda: ['8.8.8.8:80'])
                state.db.execute("INSERT INTO snapshots (source, fetched_at, candidates) VALUES ('velho', 1, '[]')")
                state.db.commit()
                self.assertEqual(state.prune(now=time.time(), retention_days=0), 1)
                self.assertEqual([row[0] for row in state.db.execute('SELECT source FROM snapshots')], ['fonte'])

    def test_snapshot_invalido_e_recarregado_da_fonte(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                state.db.execute("INSERT INTO snapshots (source, fetched_at, candidates) VALUES ('quebrado', ?, 'isto nao e json')", (time.time(),))
                state.db.execute("INSERT INTO snapshots (source, fetched_at, candidates) VALUES ('formato', ?, '{\"nao\": \"lista\"}')", (time.time(),))
                state.db.commit()
                with patch('builtins.print'):
                    self.assertEqual(state.cached('quebrado', lambda: ['8.8.8.8:80']), ['8.8.8.8:80'])
                    self.assertEqual(state.cached('formato', lambda: ['9.9.9.9:80']), ['9.9.9.9:80'])
                stored = dict(state.db.execute('SELECT source, candidates FROM snapshots'))
                self.assertEqual(json.loads(stored['quebrado']), ['8.8.8.8:80'])
                self.assertEqual(json.loads(stored['formato']), ['9.9.9.9:80'])

    def test_historico_aprovado_ignora_entradas_vazias_e_mantem_bloqueio(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                state.protect_approved('http', ['', None, '8.8.8.8:80', '8.8.8.8:80'])
                state.protect_approved('http', [])
                rows = state.db.execute('SELECT endpoint, tested_at, reason, ever_approved FROM attempts').fetchall()
                self.assertEqual(len(rows), 1)
                endpoint, tested_at, reason, ever_approved = rows[0]
                self.assertEqual((endpoint, reason, ever_approved), ('8.8.8.8:80', 'historico_aprovado', 1))
                self.assertGreater(tested_at, 0)
                with patch('estado_proxy.time.time', return_value=99999999999):
                    self.assertEqual(state.unseen('socks4', ['8.8.8.8:80'], 1), [])

    def test_registros_simultaneos_de_varias_threads(self):
        with tempfile.TemporaryDirectory() as folder:
            with SourceState(Path(folder) / 'estado.sqlite3') as state:
                def worker(start):
                    for number in range(start, start + 30):
                        state.record('http', f'8.8.8.{number}:80', None, reason='timeout', approved=False)
                threads = [threading.Thread(target=worker, args=(index * 30,)) for index in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                state.flush()
                self.assertEqual(state.db.execute('SELECT count(*) FROM attempts').fetchone()[0], 120)
                self.assertEqual(state.db.execute('SELECT failures FROM attempts LIMIT 1').fetchone()[0], 1)


class RelatorioTests(unittest.TestCase):
    def test_relatorio_vazio_cria_arquivos_validos(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'novo' / 'dir' / 'saida.txt'
            with ReportBundle(path, {'protocol': 'http'}):
                pass
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual((value['tested'], value['saved'], value['approved']), (0, 0, []))
            self.assertEqual(path.with_suffix('.urls.txt').read_text(encoding='utf-8'), '')
            self.assertEqual(path.with_suffix('.diagnostico.jsonl').read_text(encoding='utf-8'), '')
            with path.with_suffix('.csv').open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(list(csv.reader(stream)), [list(CSV_COLUMNS)])

    def test_csv_e_json_ficam_ordenados_por_rank_e_latencia(self):
        origins = {'9.9.9.9:80': ['listas', 'DNS'], '8.8.8.8:80': ['sites BR']}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'socks5'}, origins) as report:
                report.record('9.9.9.9:80', ValidationResult(True, 50, '9.9.9.9', median_ms=50, jitter_ms=5, samples_ms=[50, 50], target_status=200), True)
                report.record('8.8.8.8:80', ValidationResult(True, 20, '8.8.8.8', median_ms=20, jitter_ms=1, samples_ms=[20, 20], target_status=200), True)
                report.record('1.1.1.1:80', ValidationResult(False, error='timeout', stage='tcp'), False)
                report.record('2.2.2.2:80', ValidationResult(False, error='timeout', stage='tcp'), False)
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual([row['proxy'] for row in value['approved']], ['8.8.8.8:80', '9.9.9.9:80'])
            self.assertEqual([row['rank'] for row in value['approved']], [1, 2])
            self.assertEqual(value['failures'], {'timeout': 2})
            self.assertEqual(value['tested'], 4)
            self.assertEqual(value['saved'], 2)
            self.assertEqual(path.with_suffix('.urls.txt').read_text(encoding='utf-8').splitlines(), ['socks5h://9.9.9.9:80', 'socks5h://8.8.8.8:80'])
            with path.with_suffix('.csv').open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row['proxy'] for row in rows], ['8.8.8.8:80', '9.9.9.9:80'])
            self.assertEqual(rows[0]['proxy_url'], 'socks5h://8.8.8.8:80')
            self.assertEqual(rows[0]['rank'], '1')
            self.assertEqual(rows[0]['sources'], 'sites BR')
            self.assertEqual(rows[1]['sources'], 'listas, DNS')
            self.assertEqual(rows[0]['protocol'], 'socks5')
            self.assertEqual(rows[0]['confirmations'], '2')
            self.assertEqual(rows[0]['median_ms'], '20')
            self.assertEqual(rows[0]['checked_at'], value['approved'][0]['checked_at'])

    def test_endpoint_reavaliado_nao_duplica_urls_nem_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'socks4'}) as report:
                report.record('8.8.8.8:80', ValidationResult(True, 30, '8.8.8.8'), True)
                report.record('8.8.8.8:80', ValidationResult(True, 25, '8.8.8.8'), True)
            self.assertEqual(path.with_suffix('.urls.txt').read_text(encoding='utf-8').splitlines(), ['socks4://8.8.8.8:80'])
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(len(value['approved']), 1)
            self.assertEqual(value['approved'][0]['latency_ms'], 25)
            with path.with_suffix('.csv').open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(len(list(csv.DictReader(stream))), 1)

    def test_empate_de_latencia_tem_ordem_deterministica(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'http'}) as report:
                report.record('9.9.9.9:80', ValidationResult(True, 20, '9.9.9.9', median_ms=20), True)
                report.record('1.1.1.1:80', ValidationResult(True, 20, '1.1.1.1', median_ms=20), True)
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual([row['rank'] for row in value['approved']], [1, 2])
            self.assertEqual([row['proxy_url'] for row in value['approved']], ['http://1.1.1.1:80', 'http://9.9.9.9:80'])

    def test_diagnostico_em_jsonl_mantem_acentos_e_uma_linha_por_evento(self):
        origins = {'user:senha@8.8.8.8:80': ['fonte ção']}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'http'}, origins) as report:
                report.record('user:senha@8.8.8.8:80', ValidationResult(True, 20, '8.8.8.8'), True)
            text = path.with_suffix('.json').read_text(encoding='utf-8')
            self.assertIn('ção', text)
            lines = path.with_suffix('.diagnostico.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 1)
            row = json.loads(lines[0])
            self.assertEqual(row['proxy'], '8.8.8.8:80')
            self.assertEqual(row['sources'], ['fonte ção'])
            self.assertIs(row['selected'], True)

    def test_latencia_simples_e_reprovacao_continuam_aceitas(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'http'}) as report:
                report.record('8.8.8.8:80', 20.0, True)
                report.record('1.1.1.1:80', None, False)
            self.assertEqual(len(report.approved), 1)
            self.assertEqual(report.failures['reprovado'], 1)
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(value['approved'][0]['latency_ms'], 20.0)
            self.assertIsNone(value['approved'][0]['exit_ip'])
            self.assertEqual(value['approved'][0]['confirmations'], 0)

    def test_interrupcao_preserva_relatorio_parcial(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with self.assertRaises(KeyboardInterrupt):
                with ReportBundle(path, {'protocol': 'http'}) as report:
                    report.record('8.8.8.8:80', ValidationResult(True, 20, '8.8.8.8'), True)
                    raise KeyboardInterrupt
            value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual([row['proxy'] for row in value['approved']], ['8.8.8.8:80'])
            self.assertEqual(path.with_suffix('.urls.txt').read_text(encoding='utf-8').splitlines(), ['http://8.8.8.8:80'])
            self.assertEqual(len(path.with_suffix('.diagnostico.jsonl').read_text(encoding='utf-8').splitlines()), 1)

    def test_relatorio_existente_nao_e_sobrescrito_nem_deixa_parciais(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            path.with_suffix('.csv').write_text('anterior', encoding='utf-8')
            with self.assertRaises(FileExistsError):
                with ReportBundle(path, {'protocol': 'http'}):
                    pass
            self.assertFalse(path.with_suffix('.json').exists())
            self.assertFalse(path.with_suffix('.urls.txt').exists())
            self.assertFalse(path.with_suffix('.diagnostico.jsonl').exists())
            self.assertEqual(path.with_suffix('.csv').read_text(encoding='utf-8'), 'anterior')

    def test_escrita_atomica_nao_deixa_temporarios(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            target = folder / 'dados.json'
            write_atomic(target, 'primeiro')
            write_atomic(target, 'segundo')
            self.assertEqual(target.read_text(encoding='utf-8'), 'segundo')
            path = folder / 'saida.txt'
            with ReportBundle(path, {'protocol': 'http'}) as report:
                report.record('8.8.8.8:80', ValidationResult(True, 20, '8.8.8.8'), True)
                self.assertEqual(list(folder.glob('.*.tmp')), [])
            self.assertEqual(list(folder.glob('.*.tmp')), [])
            self.assertEqual(list(folder.glob('*.tmp')), [])

    def test_escrita_atomica_cai_para_escrita_direta_se_a_troca_falhar(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'dados.json'
            write_atomic(target, 'anterior')
            with patch('relatorio_proxy.os.replace', side_effect=OSError('arquivo em uso')), patch('relatorio_proxy.time.sleep'):
                write_atomic(target, 'novo')
            self.assertEqual(target.read_text(encoding='utf-8'), 'novo')
            self.assertEqual(list(Path(folder).glob('.*.tmp')), [])

    def test_proxy_url_respeita_protocolo_e_credenciais(self):
        self.assertEqual(proxy_url('8.8.8.8:1080', 'socks5'), 'socks5h://8.8.8.8:1080')
        self.assertEqual(proxy_url('8.8.8.8:1080', 'socks5h'), 'socks5h://8.8.8.8:1080')
        self.assertEqual(proxy_url('8.8.8.8:1080', 'http'), 'http://8.8.8.8:1080')
        self.assertEqual(proxy_url('user:pass@8.8.8.8:1080', 'socks4'), 'socks4://user:pass@8.8.8.8:1080')

    def test_update_pool_aparece_no_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saida.txt'
            with ReportBundle(path, {'protocol': 'socks4'}) as report:
                report.update_pool({'eligible': 0, 'filter': {'em_espera': 3}})
                value = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
                self.assertEqual(value['context']['last_pool']['filter']['em_espera'], 3)


class UsarProxiesTests(unittest.TestCase):
    def listing(self, folder, entries, *extra):
        folder = Path(folder)
        path = folder / 'proxies.urls.txt'
        path.write_text('\n'.join(entries) + ('\n' if entries else ''), encoding='utf-8')
        return ['--lista', str(path), '--url', URL, *extra]

    def test_lista_vazia_retorna_dois_sem_criar_transporte(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(usar_proxies.main(self.listing(folder, [])), 2)
            self.assertIn('lista vazia', stdout.getvalue())
        factory.assert_not_called()

    def test_lista_inexistente_encerra_com_erro_de_uso(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()):
            argv = ['--lista', str(Path(folder) / 'ausente.txt'), '--url', URL]
            with self.assertRaises(SystemExit) as raised:
                usar_proxies.main(argv)
        self.assertEqual(raised.exception.code, 2)

    def test_esquema_desconhecido_e_ignorado_com_mensagem(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            factory.return_value.request.return_value = Reply(200, {}, b'ok', 12.0, URL)
            argv = self.listing(folder, ['https://8.8.8.8:443', '8.8.8.8:1080'])
            self.assertEqual(usar_proxies.main(argv), 0)
            self.assertEqual(factory.return_value.request.call_count, 1)
            self.assertEqual(factory.return_value.request.call_args.args[:2], ('8.8.8.8:1080', 'http'))
        self.assertIn('esquema de proxy não suportado: https', stdout.getvalue())

    def test_backoff_cresce_entre_repeticoes_do_mesmo_endpoint(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                patch.object(usar_proxies.time, 'sleep') as sleeping, contextlib.redirect_stdout(io.StringIO()):
            factory.return_value.request.side_effect = [
                RequestFailure('timeout', 'tcp'),
                RequestFailure('erro_rede', 'tcp'),
                Reply(200, {}, b'ok', 30.0, URL),
            ]
            argv = self.listing(folder, ['8.8.8.8:1080'], '--repeticoes', '3')
            self.assertEqual(usar_proxies.main(argv), 0)
            self.assertEqual(factory.return_value.request.call_count, 3)
        self.assertEqual(sleeping.call_args_list, [call(1), call(2)])

    def test_falha_permanente_nao_repete_o_mesmo_endpoint(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                patch.object(usar_proxies.time, 'sleep') as sleeping, contextlib.redirect_stdout(io.StringIO()):
            factory.return_value.request.side_effect = [
                RequestFailure('certificado_invalido', 'tls'),
                Reply(200, {}, b'ok', 20.0, URL),
            ]
            argv = self.listing(folder, ['8.8.8.8:1080', '9.9.9.9:1080'], '--repeticoes', '3')
            self.assertEqual(usar_proxies.main(argv), 0)
            self.assertEqual(factory.return_value.request.call_count, 2)
            self.assertEqual(factory.return_value.request.call_args.args[0], '9.9.9.9:1080')
        sleeping.assert_not_called()

    def test_tentativas_respeitam_a_ordem_da_lista(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                patch.object(usar_proxies.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()) as stdout:
            factory.return_value.request.side_effect = [
                RequestFailure('timeout', 'tcp'),
                RequestFailure('timeout', 'tcp'),
            ]
            argv = self.listing(folder, ['8.8.8.1:1080', '8.8.8.2:1080', '8.8.8.3:1080'], '--tentativas', '2', '--repeticoes', '1')
            self.assertEqual(usar_proxies.main(argv), 2)
            tried = [item.args[0] for item in factory.return_value.request.call_args_list]
            self.assertEqual(tried, ['8.8.8.1:1080', '8.8.8.2:1080'])
        self.assertIn('use --tentativas 3', stdout.getvalue())

    def test_saida_e_atomica_e_nunca_sobrescreve(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'pagina.html'
            with patch.object(usar_proxies, 'Transport') as factory, contextlib.redirect_stdout(io.StringIO()):
                factory.return_value.request.return_value = Reply(200, {}, b'<html>ok</html>', 20.0, URL)
                argv = self.listing(folder, ['8.8.8.8:1080'], '--saida', str(output))
                self.assertEqual(usar_proxies.main(argv), 0)
                self.assertEqual(output.read_bytes(), b'<html>ok</html>')
                self.assertEqual(list(Path(folder).glob('.*.tmp')), [])
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    usar_proxies.main(argv)
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(output.read_bytes(), b'<html>ok</html>')

    def test_saida_em_diretorio_inexistente_e_criada(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                contextlib.redirect_stdout(io.StringIO()):
            output = Path(folder) / 'sub' / 'dir' / 'pagina.bin'
            factory.return_value.request.return_value = Reply(200, {}, b'\x00\x01corpo', 20.0, URL)
            self.assertEqual(usar_proxies.main(self.listing(folder, ['8.8.8.8:1080'], '--saida', str(output))), 0)
            self.assertEqual(output.read_bytes(), b'\x00\x01corpo')

    def test_resposta_fora_de_2xx_retorna_dois_e_nao_salva(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                contextlib.redirect_stdout(io.StringIO()):
            output = Path(folder) / 'pagina.html'
            factory.return_value.request.return_value = Reply(404, {}, b'nada', 15.0, URL)
            argv = self.listing(folder, ['8.8.8.8:1080'], '--saida', str(output))
            self.assertEqual(usar_proxies.main(argv), 2)
            self.assertFalse(output.exists())

    def test_erro_ao_gravar_saida_retorna_um(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(usar_proxies, 'Transport') as factory, \
                patch.object(usar_proxies, 'save', side_effect=OSError('disco cheio')), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as stderr:
            factory.return_value.request.return_value = Reply(200, {}, b'ok', 20.0, URL)
            argv = self.listing(folder, ['8.8.8.8:1080'], '--saida', str(Path(folder) / 'pagina.html'))
            self.assertEqual(usar_proxies.main(argv), 1)
        self.assertIn('não foi possível salvar', stderr.getvalue())

    def test_leitura_da_lista_ignora_bom_comentarios_e_repetidos(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'lista.txt'
            path.write_bytes('\ufeff# comentário\n8.8.8.8:1080\n\n9.9.9.9:1080\n8.8.8.8:1080\n'.encode('utf-8'))
            self.assertEqual(usar_proxies.read_listing(path), ['8.8.8.8:1080', '9.9.9.9:1080'])

    def test_backend_normaliza_esquema_e_credenciais(self):
        self.assertEqual(usar_proxies.backend('socks5h://user:pass@8.8.8.8:1080', 'http'), ('socks5', 'user:pass@8.8.8.8:1080'))
        self.assertEqual(usar_proxies.backend('8.8.8.8:8080', 'socks4'), ('socks4', '8.8.8.8:8080'))
        with self.assertRaises(ValueError):
            usar_proxies.backend('ftp://8.8.8.8:21', 'http')

    def test_timeout_e_url_invalidos_sao_rejeitados(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()):
            argv = self.listing(folder, ['8.8.8.8:1080'], '--timeout', '0')
            with self.assertRaises(SystemExit) as raised:
                usar_proxies.main(argv)
            self.assertEqual(raised.exception.code, 2)
            with self.assertRaises(SystemExit) as raised:
                usar_proxies.main(['--lista', argv[1], '--url', 'ftp://example.com/'])
            self.assertEqual(raised.exception.code, 2)

    def test_ajuda_documenta_codigos_de_saida(self):
        text = usar_proxies.build_parser().format_help()
        self.assertIn('--saida', text)
        self.assertIn('códigos de saída', text)

    def test_save_recusa_sobrescrever_arquivo_existente(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'pagina.html'
            target.write_bytes(b'antigo')
            with self.assertRaises(FileExistsError):
                usar_proxies.save(target, b'novo')
            self.assertEqual(target.read_bytes(), b'antigo')
            self.assertEqual(list(Path(folder).glob('.*.tmp')), [])


if __name__ == '__main__':
    unittest.main()
