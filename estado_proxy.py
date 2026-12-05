"""Snapshots, tentativas com espera progressiva e bloqueio dos aprovados."""

import json
from pathlib import Path
import sqlite3
import threading
import time


TEMPORARY_FAILURES = {
    'falha_temporaria', 'legado_temporario', 'validado_nao_exportado',
    'timeout', 'conexao_recusada', 'erro_rede', 'negociacao_proxy',
    'erro_tls', 'resposta_incompleta', 'resposta_invalida',
    'latencia_excedida', 'saida_variavel', 'http_429',
    'http_500', 'http_502', 'http_503', 'http_504',
}


class SourceState:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.pending = 0
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS snapshots (
                source TEXT PRIMARY KEY, fetched_at REAL NOT NULL, candidates TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attempts (
                protocol TEXT NOT NULL, endpoint TEXT NOT NULL,
                tested_at REAL NOT NULL, latency REAL,
                PRIMARY KEY (protocol, endpoint)
            );
        ''')
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(attempts)')}
        migration = 'ever_approved' not in columns
        try:
            self.db.execute('BEGIN IMMEDIATE')
            for name, declaration in (('reason', 'TEXT'), ('ever_approved', 'INTEGER NOT NULL DEFAULT 0'), ('failures', 'INTEGER NOT NULL DEFAULT 0')):
                if name not in columns:
                    self.db.execute(f'ALTER TABLE attempts ADD COLUMN {name} {declaration}')
            if migration:
                self.db.execute("UPDATE attempts SET ever_approved=CASE WHEN latency IS NOT NULL THEN 1 ELSE 0 END, reason=CASE WHEN latency IS NOT NULL THEN 'aprovado_legado' ELSE 'legado_temporario' END, failures=CASE WHEN latency IS NULL THEN 1 ELSE 0 END")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            self.db.close()
            raise
        self.last_filter = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        with self.lock:
            self.db.commit()
            self.db.close()

    def cached(self, key, loader, ttl=86400, force=False):
        with self.lock:
            row = self.db.execute('SELECT fetched_at, candidates FROM snapshots WHERE source=?', (key,)).fetchone()
        previous = json.loads(row[1]) if row else None
        if row and not force and 0 <= time.time() - row[0] < ttl:
            return previous
        candidates = list(dict.fromkeys(loader()))
        # Uma resposta vazia não deve apagar um snapshot útil nem renovar seu TTL.
        if not candidates and previous:
            return previous
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?)', (key, time.time(), json.dumps(candidates, ensure_ascii=False)))
            self.db.commit()
            self.pending = 0
        return candidates

    def unseen(self, protocol, candidates, retest_hours=0):
        with self.lock:
            rows = self.db.execute('SELECT endpoint, tested_at, reason, ever_approved, failures FROM attempts WHERE protocol=? OR ever_approved=1', (protocol,)).fetchall()
        records = {}
        for row in rows:
            if row[0] not in records or row[3]:
                records[row[0]] = row
        fresh, retry = [], []
        stats = {'inéditos': 0, 'retestes': 0, 'aprovados_bloqueados': 0, 'em_espera': 0, 'falhas_permanentes': 0}
        now = time.time()
        for value in dict.fromkeys(candidates):
            row = records.get(value)
            if row is None:
                fresh.append(value)
                stats['inéditos'] += 1
            elif row[3]:
                stats['aprovados_bloqueados'] += 1
            elif row[2] not in TEMPORARY_FAILURES:
                stats['falhas_permanentes'] += 1
            elif retest_hours > 0 and now - row[1] >= retest_hours * 3600 * 2 ** min(max(row[4]-1, 0), 3):
                retry.append(value)
                stats['retestes'] += 1
            else:
                stats['em_espera'] += 1
        self.last_filter = stats
        return fresh + retry

    def record(self, protocol, candidate, latency, *, reason=None, approved=None):
        approved = latency is not None if approved is None else approved
        reason = reason or ('aprovado' if approved else 'validado_nao_exportado' if latency is not None else 'falha_temporaria')
        with self.lock:
            self.db.execute('''
                INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(protocol,endpoint) DO UPDATE SET
                tested_at=excluded.tested_at, latency=excluded.latency, reason=excluded.reason,
                ever_approved=MAX(attempts.ever_approved,excluded.ever_approved),
                failures=CASE WHEN excluded.latency IS NULL THEN attempts.failures+1 ELSE 0 END
            ''', (protocol, candidate, time.time(), latency, reason, int(approved), int(latency is None)))
            self.pending += 1
            if self.pending >= 64:
                self.flush()

    def protect_approved(self, protocol, candidates):
        """Import prior exports without turning them into retryable failures."""
        with self.lock:
            self.db.executemany('''
                INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures)
                VALUES (?,?,0,NULL,'historico_aprovado',1,0)
                ON CONFLICT(protocol,endpoint) DO UPDATE SET ever_approved=1
            ''', ((protocol, candidate) for candidate in candidates))
            self.flush()

    def flush(self):
        with self.lock:
            self.db.commit()
            self.pending = 0
