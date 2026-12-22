"""Exportação pronta para scripts e diagnóstico de cada candidato."""

from collections import Counter, defaultdict
from contextlib import ExitStack
import csv
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import sys
import time

from validacao_proxy import ValidationResult


# Ordem estável das colunas do CSV: as originais primeiro, as novas no fim.
CSV_COLUMNS = (
    'proxy_url', 'exit_ip', 'latency_ms', 'median_ms', 'jitter_ms', 'confirmations',
    'target_status', 'sources', 'checked_at', 'rank', 'proxy', 'protocol',
)
TEMP_ATTEMPTS = 3
NO_SOURCE = 'origem não informada'


def proxy_url(candidate, protocol):
    return f'{"socks5h" if protocol == "socks5" else protocol}://{candidate}'


def write_atomic(path, text, encoding='utf-8'):
    """Grava o conteúdo inteiro por troca atômica; nunca deixa arquivo pela metade."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    try:
        with temporary.open('w', encoding=encoding, newline='') as stream:
            stream.write(text)
            stream.flush()
        for attempt in range(TEMP_ATTEMPTS):
            try:
                os.replace(temporary, path)
                return path
            except OSError:
                # No Windows um leitor pode segurar o arquivo por alguns instantes.
                if attempt + 1 < TEMP_ATTEMPTS:
                    time.sleep(0.05)
        with path.open('w', encoding=encoding, newline='') as stream:
            stream.write(text)
            stream.flush()
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return path


class ReportBundle:
    def __init__(self, path, context, origins=None):
        self.path = Path(path)
        # Descarte também o campo enviado por versões anteriores do motor.
        self.context = {key: value for key, value in context.items() if key != 'direct_ips'}
        self.origins = origins if origins is not None else {}
        self.approved = []
        self.failures = Counter()
        self.source_stats = defaultdict(Counter)
        self.tested = 0
        self.started = time.monotonic()
        self.last_update = self.started
        self.stack = ExitStack()
        self.audit_path = self.path.with_suffix('.diagnostico.jsonl')
        self.urls_path = self.path.with_suffix('.urls.txt')
        self.csv_path = self.path.with_suffix('.csv')
        self.json_path = self.path.with_suffix('.json')
        self._url_index = {}

    def __enter__(self):
        created = []
        try:
            # Nunca falha por diretório inexistente.
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Criação exclusiva: um relatório anterior nunca é sobrescrito.
            for target in (self.audit_path, self.urls_path, self.csv_path, self.json_path):
                target.open('x', encoding='utf-8').close()
                created.append(target)
            self.audit = self.stack.enter_context(self.audit_path.open('a', encoding='utf-8', newline='\n'))
            self.urls = self.stack.enter_context(self.urls_path.open('a', encoding='utf-8', newline='\n'))
            self._snapshot()
            return self
        except BaseException:
            self.stack.close()
            for target in created:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def __exit__(self, *args):
        try:
            self._snapshot()
        except (OSError, ValueError, TypeError) as error:
            print(f'[relatório] não foi possível atualizar o JSON/CSV: {error}', file=sys.stderr)
        finally:
            try:
                elapsed = max(time.monotonic() - self.started, 0.001)
                print(f'[resumo] {self.tested} testados | {len(self.approved)} salvos | {self.tested / elapsed:.1f} testes/s')
                if self.failures:
                    print('[reprovações] ' + ' | '.join(f'{reason}: {count}' for reason, count in self.failures.most_common()))
            finally:
                self.stack.close()
        return False

    def record(self, candidate, result, selected):
        if not isinstance(result, ValidationResult):
            result = ValidationResult(result is not None, result, error=None if result is not None else 'reprovado')
        self.tested += 1
        names = list(self.origins.get(candidate) or [NO_SOURCE])
        error = result.error
        if not result.ok:
            self.failures[error or 'reprovado'] += 1
        for name in names:
            stats = self.source_stats[name]
            stats['tested'] += 1
            stats['valid'] += int(result.ok)
            stats['saved'] += int(bool(selected))
        row = asdict(result)
        row.update(proxy=candidate.rsplit('@', 1)[-1], selected=bool(selected), sources=names)
        self._audit(row)
        if selected:
            self._approve(candidate, row)
            self._snapshot()
        if time.monotonic() - self.last_update >= 3:
            print(f'[painel] {self.tested} testados | {len(self.approved)} salvos | {self.failures.get("timeout", 0)} timeouts')
            self._snapshot()
            self.last_update = time.monotonic()

    def update_pool(self, details):
        self.context['last_pool'] = details
        self._snapshot()

    # ------------------------------------------------------------------ internos

    def _audit(self, row):
        try:
            line = json.dumps(row, ensure_ascii=False, default=str)
        except (TypeError, ValueError) as error:
            line = json.dumps({'erro': f'diagnóstico não serializável: {error}'}, ensure_ascii=False)
        self.audit.write(line + '\n')
        self.audit.flush()

    def _approve(self, candidate, row):
        url = proxy_url(candidate, self.context.get('protocol') or 'http')
        row['proxy_url'] = url
        row['confirmations'] = len(row.get('samples_ms') or [])
        row['protocol'] = self.context.get('protocol')
        index = self._url_index.get(url)
        if index is not None:
            # Reavaliação do mesmo endpoint: substitui a linha, sem duplicar a lista.
            self.approved[index] = row
            return
        self._url_index[url] = len(self.approved)
        self.approved.append(row)
        self.urls.write(url + '\n')
        self.urls.flush()

    def _ranking(self):
        return sorted(
            enumerate(self.approved),
            key=lambda item: (
                item[1].get('median_ms') or item[1].get('latency_ms') or 0,
                item[1].get('jitter_ms') or 0,
                item[1].get('proxy_url') or '',
                item[0],
            ),
        )

    def _snapshot(self):
        ranked = [row for _, row in self._ranking()]
        for position, row in enumerate(ranked, 1):
            row['rank'] = position
        value = {
            'context': self.context,
            'tested': self.tested,
            'saved': len(ranked),
            'failures': dict(self.failures.most_common()),
            'sources': {key: dict(sorted(self.source_stats[key].items())) for key in sorted(self.source_stats)},
            'approved': ranked,
        }
        write_atomic(self.json_path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        self._write_csv(ranked)

    def _write_csv(self, ranked):
        buffer = io.StringIO(newline='')
        writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), extrasaction='ignore')
        writer.writeheader()
        for row in ranked:
            writer.writerow({
                'proxy_url': row.get('proxy_url'),
                'exit_ip': row.get('exit_ip'),
                'latency_ms': row.get('latency_ms'),
                'median_ms': row.get('median_ms'),
                'jitter_ms': row.get('jitter_ms'),
                'confirmations': row.get('confirmations'),
                'target_status': row.get('target_status'),
                'sources': ', '.join(row.get('sources') or []),
                'checked_at': row.get('checked_at'),
                'rank': row.get('rank'),
                'proxy': row.get('proxy'),
                'protocol': row.get('protocol') or self.context.get('protocol'),
            })
        # utf-8-sig mantém a acentuação legível no Excel.
        write_atomic(self.csv_path, buffer.getvalue(), encoding='utf-8-sig')
