"""Exportação pronta para scripts e diagnóstico de cada candidato."""

from collections import Counter, defaultdict
from contextlib import ExitStack
import csv
from dataclasses import asdict
import json
from pathlib import Path
import time

from validacao_proxy import ValidationResult


def proxy_url(candidate, protocol):
    return f'{"socks5h" if protocol == "socks5" else protocol}://{candidate}'


class ReportBundle:
    def __init__(self, path, context, origins=None):
        self.path = Path(path)
        self.context = context
        self.origins = origins if origins is not None else {}
        self.approved = []
        self.failures = Counter()
        self.source_stats = defaultdict(Counter)
        self.tested = 0
        self.started = time.monotonic()
        self.last_update = self.started
        self.stack = ExitStack()

    def __enter__(self):
        try:
            self.audit = self.stack.enter_context(self.path.with_suffix('.diagnostico.jsonl').open('x', encoding='utf-8'))
            self.urls = self.stack.enter_context(self.path.with_suffix('.urls.txt').open('x', encoding='utf-8'))
            self.csv_file = self.stack.enter_context(self.path.with_suffix('.csv').open('x', encoding='utf-8-sig', newline=''))
            self.json_file = self.stack.enter_context(self.path.with_suffix('.json').open('x', encoding='utf-8'))
            self.writer = csv.DictWriter(self.csv_file, fieldnames=['proxy_url', 'exit_ip', 'latency_ms', 'median_ms', 'jitter_ms', 'confirmations', 'target_status', 'sources', 'checked_at'])
            self.writer.writeheader()
            self._snapshot()
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *args):
        try:
            self._snapshot()
            elapsed = max(time.monotonic() - self.started, 0.001)
            print(f'[resumo] {self.tested} testados | {len(self.approved)} salvos | {self.tested / elapsed:.1f} testes/s')
            if self.failures:
                print('[reprovações] ' + ' | '.join(f'{reason}: {count}' for reason, count in self.failures.most_common()))
        finally:
            self.stack.close()

    def record(self, candidate, result, selected):
        if not isinstance(result, ValidationResult):
            result = ValidationResult(result is not None, result, error=None if result is not None else 'reprovado')
        self.tested += 1
        names = self.origins.get(candidate, ['origem não informada'])
        error = result.error
        if not result.ok:
            self.failures[error or 'reprovado'] += 1
        for name in names:
            self.source_stats[name]['tested'] += 1
            self.source_stats[name]['valid'] += int(result.ok)
            self.source_stats[name]['saved'] += int(selected)
        row = asdict(result)
        row.update(proxy=candidate.rsplit('@', 1)[-1], selected=selected, sources=names)
        self.audit.write(json.dumps(row, ensure_ascii=False)+'\n')
        self.audit.flush()
        if selected:
            row['proxy_url'] = proxy_url(candidate, self.context['protocol'])
            row['confirmations'] = len(result.samples_ms)
            self.approved.append(row)
            self.urls.write(row['proxy_url']+'\n')
            self.urls.flush()
            self.writer.writerow({key: ', '.join(names) if key == 'sources' else row.get(key) for key in self.writer.fieldnames})
            self.csv_file.flush()
            self._snapshot()
        if time.monotonic() - self.last_update >= 3:
            print(f'[painel] {self.tested} testados | {len(self.approved)} salvos | {self.failures.get("timeout", 0)} timeouts')
            self._snapshot()
            self.last_update = time.monotonic()

    def update_pool(self, details):
        self.context['last_pool'] = details
        self._snapshot()

    def _snapshot(self):
        ranked = sorted(self.approved, key=lambda row: (row.get('median_ms') or row.get('latency_ms') or 0, row.get('jitter_ms') or 0))
        value = {'context': self.context, 'tested': self.tested, 'saved': len(ranked), 'failures': dict(self.failures), 'sources': {key: dict(value) for key, value in self.source_stats.items()}, 'approved': ranked}
        self.json_file.seek(0)
        json.dump(value, self.json_file, ensure_ascii=False, indent=2)
        self.json_file.truncate()
        self.json_file.flush()
