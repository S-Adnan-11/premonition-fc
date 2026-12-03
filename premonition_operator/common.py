"""Strict private-file boundaries and small portable durability helpers."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent


class OperatorError(ValueError):
    """An operation stopped without bypassing a safety gate."""


def now():
    return datetime.now(timezone.utc)


def stamp(at=None):
    return (at or now()).astimezone(timezone.utc).isoformat()


def instant(value):
    from prospective_trial.contracts import instant as parse
    try:
        return parse(value)
    except (ValueError, TypeError) as exc:
        raise OperatorError('An aware timestamp is required') from exc


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def object_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise OperatorError('Duplicate JSON key')
            result[key] = value
        return result
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(OperatorError('Nonfinite JSON value')))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise OperatorError('Cannot read the specified JSON input') from exc


def private_path(path):
    """Reject traversal spellings, links, source trees and all Git worktrees."""
    raw = Path(path).absolute()
    if '..' in raw.parts:
        raise OperatorError('Parent traversal is prohibited')
    for ancestor in (raw, *raw.parents):
        if ancestor.is_symlink() or (hasattr(ancestor, 'is_junction') and ancestor.is_junction()):
            raise OperatorError('Linked private paths are prohibited')
    target = raw.resolve()
    if target == ROOT or ROOT in target.parents or any((p/'.git').exists() for p in (target, *target.parents)):
        raise OperatorError('Operational files belong outside Git worktrees')
    if target.is_file() and target.stat().st_nlink != 1:
        raise OperatorError('Hardlinked private files are prohibited')
    return target


def write_new(path, value):
    target = private_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)+'\n')
        stream.flush()
        os.fsync(stream.fileno())
    return target


def identifier(value, label='identifier'):
    if not isinstance(value, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}', value) is None:
        raise OperatorError('Invalid '+label)
    return value


@contextmanager
def file_lock(path):
    """An OS-held advisory lock releases on process exit; lock files are retained."""
    target = private_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('a+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise OperatorError('Another worker holds this private lock') from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
