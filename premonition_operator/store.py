"""Durable private reservations and append-only stage receipts."""
from contextlib import contextmanager
import json
import sqlite3

from .common import OperatorError, canonical, object_hash, private_path, stamp
from . import VERSION


def workspace(path):
    target = private_path(path)
    target.mkdir(parents=True, exist_ok=True)
    return target


@contextmanager
def transaction(root):
    path = private_path(workspace(root)/'operator.sqlite3')
    for suffix in ('-journal','-wal','-shm'):
        sidecar = private_path(str(path)+suffix)
        if sidecar.exists() and not sidecar.is_file():
            raise OperatorError('An operator database sidecar is not a regular file')
    fresh = not path.exists() or path.stat().st_size == 0
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        if not fresh:
            try:
                version = db.execute('SELECT version FROM metadata').fetchall()
            except sqlite3.Error as exc:
                raise OperatorError('The existing file is not an operator database; preserve it') from exc
            if len(version) != 1 or version[0]['version'] != VERSION:
                raise OperatorError('Operator store version differs')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS metadata (version TEXT NOT NULL)')
        version = db.execute('SELECT version FROM metadata').fetchall()
        if not version:
            db.execute('INSERT INTO metadata VALUES (?)', (VERSION,))
        elif len(version) != 1 or version[0]['version'] != VERSION:
            raise OperatorError('Operator store version differs')
        db.execute('CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS allowances (id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, allowance_id TEXT NOT NULL, plan_id TEXT NOT NULL, status TEXT NOT NULL, request_hash TEXT NOT NULL, quota_hash TEXT NOT NULL, reserved_at TEXT NOT NULL, snapshot TEXT, UNIQUE(allowance_id, plan_id))')
        db.execute('CREATE TABLE IF NOT EXISTS responses (attempt_id INTEGER PRIMARY KEY, body BLOB NOT NULL, metadata TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL, before_head TEXT, after_head TEXT, exit_code INTEGER, output_hashes TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS receipts (seq INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, kind TEXT NOT NULL, reference TEXT NOT NULL, details TEXT NOT NULL, previous_hash TEXT NOT NULL, receipt_hash TEXT UNIQUE NOT NULL)')
        for action in ('UPDATE', 'DELETE'):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS receipt_no_{action.lower()} BEFORE {action} ON receipts BEGIN SELECT RAISE(ABORT, 'Receipt is append-only'); END")
        for table in ('plans','allowances','responses'):
            for action in ('UPDATE','DELETE'):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'Pinned accounting evidence is immutable'); END")
        db.execute("CREATE TRIGGER IF NOT EXISTS attempts_no_delete BEFORE DELETE ON attempts BEGIN SELECT RAISE(ABORT, 'Consumed attempts are permanent'); END")
        db.execute("CREATE TRIGGER IF NOT EXISTS attempts_identity_immutable BEFORE UPDATE ON attempts WHEN OLD.id IS NOT NEW.id OR OLD.allowance_id IS NOT NEW.allowance_id OR OLD.plan_id IS NOT NEW.plan_id OR OLD.request_hash IS NOT NEW.request_hash OR OLD.quota_hash IS NOT NEW.quota_hash OR OLD.reserved_at IS NOT NEW.reserved_at BEGIN SELECT RAISE(ABORT, 'Attempt identity is immutable'); END")
        db.execute("CREATE TRIGGER IF NOT EXISTS operation_identity_immutable BEFORE UPDATE ON operations WHEN OLD.id IS NOT NEW.id OR OLD.payload IS NOT NEW.payload OR OLD.before_head IS NOT NEW.before_head BEGIN SELECT RAISE(ABORT, 'Operation identity is immutable'); END")
        yield db
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    finally:
        db.close()


def receipt(db, kind, reference, details=None, at=None):
    last = db.execute('SELECT seq, receipt_hash FROM receipts ORDER BY seq DESC LIMIT 1').fetchone()
    event = {'seq':last['seq']+1 if last else 1, 'at_utc':stamp(at), 'kind':kind,
        'reference':str(reference), 'details':details or {}, 'previous_hash':last['receipt_hash'] if last else '0'*64}
    checksum = object_hash(event)
    db.execute('INSERT INTO receipts VALUES (?,?,?,?,?,?,?)', (event['seq'],event['at_utc'],kind,str(reference),canonical(event['details']),event['previous_hash'],checksum))
    return dict(event, receipt_hash=checksum)


def receipts(db):
    result, previous = [], '0'*64
    for row in db.execute('SELECT * FROM receipts ORDER BY seq'):
        event = dict(row)
        event['details'] = json.loads(event['details'])
        checksum = event.pop('receipt_hash')
        if event['seq'] != len(result)+1 or event['previous_hash'] != previous or object_hash(event) != checksum:
            raise OperatorError('Operator receipt chain failed')
        result.append(dict(event, receipt_hash=checksum)); previous = checksum
    return result
