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

# Colunas criadas depois da primeira versão do banco; a migração compara com
# PRAGMA table_info, então rodar de novo é sempre seguro.
ADDITIONAL_COLUMNS = (
    ('reason', 'TEXT'),
    ('ever_approved', 'INTEGER NOT NULL DEFAULT 0'),
    ('failures', 'INTEGER NOT NULL DEFAULT 0'),
)

SCHEMA = '''
    CREATE TABLE IF NOT EXISTS snapshots (
        source TEXT PRIMARY KEY, fetched_at REAL NOT NULL, candidates TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS attempts (
        protocol TEXT NOT NULL, endpoint TEXT NOT NULL,
        tested_at REAL NOT NULL, latency REAL,
        PRIMARY KEY (protocol, endpoint)
    );
'''

SCHEMA_VERSION = 2
APPROVED_INDEX = 'attempts_ever_approved'
BUSY_TIMEOUT_SECONDS = 30.0
# Tentativas antigas sem aprovação são descartadas; aprovações nunca são
# removidas, porque são a lista de bloqueio permanente.
DEFAULT_RETENTION_DAYS = 45
DEFAULT_SNAPSHOT_DAYS = 90
PRUNE_INTERVAL_SECONDS = 3600
# Sintomas de arquivo SQLite corrompido (e não de bloqueio ou permissão).
CORRUPTION_MARKERS = ('not a database', 'malformed', 'encrypted')


def is_corruption(error):
    message = str(error).lower()
    return any(marker in message for marker in CORRUPTION_MARKERS)


class SourceState:
    def __init__(self, path, retention_days=DEFAULT_RETENTION_DAYS, snapshot_days=DEFAULT_SNAPSHOT_DAYS):
        self.path = Path(path)
        self.retention_days = retention_days
        self.snapshot_days = snapshot_days
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.pending = 0
        self.last_filter = {}
        self._last_prune = None
        self.db = self._connect()

    # ------------------------------------------------------------------ abertura

    def _connect(self):
        try:
            return self._open()
        except sqlite3.DatabaseError as exc:
            if not is_corruption(exc):
                raise
            backup = self._quarantine()
            print(f'[estado corrompido] {self.path.name} movido para {backup.name}; um banco novo será criado')
            return self._open()

    def _quarantine(self):
        """Renomeia o banco corrompido (e os arquivos WAL/SHM) em vez de apagá-lo."""
        stamp = time.strftime('%Y%m%d_%H%M%S')
        backup = self.path.with_name(f'{self.path.name}.corrompido_{stamp}')
        counter = 1
        while backup.exists():
            backup = self.path.with_name(f'{self.path.name}.corrompido_{stamp}_{counter}')
            counter += 1
        for suffix in ('', '-wal', '-shm'):
            origin = self.path.with_name(self.path.name + suffix)
            if not origin.exists():
                continue
            try:
                origin.replace(backup.with_name(backup.name + suffix))
            except OSError:
                try:
                    origin.unlink()
                except OSError:
                    pass
        return backup

    def _open(self):
        db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS, check_same_thread=False)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=NORMAL')
            db.executescript(SCHEMA)
            self._migrate(db)
            db.execute(f'CREATE INDEX IF NOT EXISTS {APPROVED_INDEX} ON attempts(ever_approved, tested_at)')
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            db.commit()
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _migrate(db):
        """Adiciona as colunas novas e converte registros legados uma única vez."""
        columns = {row[1] for row in db.execute('PRAGMA table_info(attempts)')}
        legacy = 'ever_approved' not in columns
        if not legacy and all(name in columns for name, _ in ADDITIONAL_COLUMNS):
            return
        if db.in_transaction:
            db.commit()
        # Trava de escrita: duas execuções não migram o mesmo banco ao mesmo tempo.
        db.execute('BEGIN IMMEDIATE')
        try:
            columns = {row[1] for row in db.execute('PRAGMA table_info(attempts)')}
            legacy = 'ever_approved' not in columns
            for name, declaration in ADDITIONAL_COLUMNS:
                if name in columns:
                    continue
                try:
                    db.execute(f'ALTER TABLE attempts ADD COLUMN {name} {declaration}')
                except sqlite3.OperationalError as exc:
                    if 'duplicate column' not in str(exc).lower():
                        raise
            if legacy:
                db.execute("""
                    UPDATE attempts SET
                        ever_approved=CASE WHEN latency IS NOT NULL THEN 1 ELSE 0 END,
                        reason=CASE WHEN latency IS NOT NULL THEN 'aprovado_legado' ELSE 'legado_temporario' END,
                        failures=CASE WHEN latency IS NULL THEN 1 ELSE 0 END
                """)
            db.commit()
        except BaseException:
            db.rollback()
            raise

    # ------------------------------------------------------------------ contexto

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False

    def close(self):
        """Confirma o que está pendente, consolida o WAL e fecha a conexão."""
        with self.lock:
            if self.db is None:
                return
            try:
                self.db.commit()
                self.pending = 0
                self._checkpoint()
            finally:
                self.db.close()
                self.db = None

    def _checkpoint(self):
        # PASSIVE nunca espera leitores: evita travar o encerramento com outro processo aberto.
        try:
            self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------------ snapshots

    def cached(self, key, loader, ttl=86400, force=False):
        with self.lock:
            row = self.db.execute('SELECT fetched_at, candidates FROM snapshots WHERE source=?', (key,)).fetchone()
        previous = None
        if row:
            try:
                previous = json.loads(row[1])
            except (TypeError, ValueError):
                print(f'[snapshot inválido] {key}: a fonte será baixada novamente')
                previous = None
            else:
                if not isinstance(previous, list):
                    previous = None
        if previous is not None and not force and 0 <= time.time() - row[0] < ttl:
            return previous
        candidates = list(dict.fromkeys(loader()))
        # Uma resposta vazia não deve apagar um snapshot útil nem renovar seu TTL.
        if not candidates and previous:
            return previous
        with self.lock:
            self.db.execute('''
                INSERT INTO snapshots (source, fetched_at, candidates) VALUES (?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET fetched_at=excluded.fetched_at, candidates=excluded.candidates
            ''', (key, time.time(), json.dumps(candidates, ensure_ascii=False)))
            self.db.commit()
            self.pending = 0
        return candidates

    # ------------------------------------------------------------------ tentativas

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
        now = time.time()
        with self.lock:
            self.db.execute('''
                INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(protocol,endpoint) DO UPDATE SET
                tested_at=excluded.tested_at, latency=excluded.latency, reason=excluded.reason,
                ever_approved=MAX(attempts.ever_approved,excluded.ever_approved),
                failures=CASE WHEN excluded.latency IS NULL THEN attempts.failures+1 ELSE 0 END
            ''', (protocol, candidate, now, latency, reason, int(bool(approved)), int(latency is None)))
            self.pending += 1
            if self.pending >= 64:
                self.flush()
            self._maybe_prune(now)

    def protect_approved(self, protocol, candidates):
        """Import prior exports without turning them into retryable failures."""
        entries = list(dict.fromkeys(value for value in candidates if isinstance(value, str) and value))
        if not entries:
            return
        now = time.time()
        with self.lock:
            self.db.executemany('''
                INSERT INTO attempts (protocol,endpoint,tested_at,latency,reason,ever_approved,failures)
                VALUES (?,?,?,NULL,'historico_aprovado',1,0)
                ON CONFLICT(protocol,endpoint) DO UPDATE SET ever_approved=1
            ''', ((protocol, value, now) for value in entries))
            self.flush()

    def flush(self):
        with self.lock:
            if self.db is None:
                return
            self.db.commit()
            self.pending = 0

    # ------------------------------------------------------------------ manutenção

    def _maybe_prune(self, now=None):
        if self.retention_days is None and self.snapshot_days is None:
            return 0
        current = time.monotonic()
        if self._last_prune is not None and current - self._last_prune < PRUNE_INTERVAL_SECONDS:
            return 0
        self._last_prune = current
        return self.prune(now=now)

    def prune(self, now=None, retention_days=None, snapshot_days=None):
        """Descarta tentativas antigas (nunca aprovados) e snapshots abandonados.

        Devolve quantas linhas foram removidas. `retention_days`/`snapshot_days`
        iguais a zero ou None desativam a remoção correspondente.
        """
        retention = self.retention_days if retention_days is None else retention_days
        snapshots_ttl = self.snapshot_days if snapshot_days is None else snapshot_days
        now = time.time() if now is None else now
        removed = 0
        with self.lock:
            if self.db is None:
                return 0
            if retention is not None and retention > 0:
                cursor = self.db.execute(
                    'DELETE FROM attempts WHERE ever_approved=0 AND tested_at < ?',
                    (now - retention * 86400,),
                )
                removed += max(cursor.rowcount, 0)
            if snapshots_ttl is not None and snapshots_ttl > 0:
                cursor = self.db.execute(
                    'DELETE FROM snapshots WHERE fetched_at < ?',
                    (now - snapshots_ttl * 86400,),
                )
                removed += max(cursor.rowcount, 0)
            if removed:
                self.db.commit()
        return removed
