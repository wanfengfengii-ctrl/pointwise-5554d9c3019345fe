import json
import sqlite3
from contextlib import contextmanager

from workshop_http import json_text


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS intakes (
    intake_id TEXT PRIMARY KEY,
    set_id TEXT NOT NULL,
    piece_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE(set_id, piece_id)
);
CREATE TABLE IF NOT EXISTS intake_requests (
    request_id TEXT PRIMARY KEY,
    intake_id TEXT NOT NULL REFERENCES intakes(intake_id)
);
CREATE TABLE IF NOT EXISTS production (
    intake_id TEXT PRIMARY KEY REFERENCES intakes(intake_id),
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs (
    set_id TEXT NOT NULL,
    piece_id TEXT NOT NULL,
    intake_id TEXT NOT NULL UNIQUE REFERENCES production(intake_id),
    payload TEXT NOT NULL,
    PRIMARY KEY(set_id, piece_id)
);
CREATE TABLE IF NOT EXISTS covered_handoffs (
    set_id TEXT NOT NULL,
    piece_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    intake_id TEXT NOT NULL,
    parent_handoff_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    hole TEXT NOT NULL,
    translation TEXT NOT NULL,
    PRIMARY KEY(set_id, piece_id),
    UNIQUE(set_id)
);
CREATE TABLE IF NOT EXISTS covered_events (
    set_id TEXT NOT NULL,
    piece_id TEXT NOT NULL,
    n INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(set_id, piece_id, n)
);
CREATE TABLE IF NOT EXISTS covered_returns (
    set_id TEXT NOT NULL,
    piece_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(set_id, piece_id)
);
CREATE TABLE IF NOT EXISTS covered_requests (
    request_id TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    payload TEXT NOT NULL
);
'''


def open_cut_store(path, initialize=False):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        if initialize:
            db.executescript(_SCHEMA)
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def cut_transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _read(db, sql, params):
    row = db.execute(sql, params).fetchone()
    return None if row is None else json.loads(row[0])


def find_intake_by_request(db, request_id):
    return _read(db, 'SELECT payload FROM intakes JOIN intake_requests USING(intake_id) WHERE request_id=?',
                 (request_id,))


def find_intake_by_responsibility(db, set_id, piece_id):
    return _read(db, 'SELECT payload FROM intakes WHERE set_id=? AND piece_id=?', (set_id, piece_id))


def save_intake(db, receipt):
    duty = receipt['duty']
    db.execute('INSERT INTO intakes VALUES (?, ?, ?, ?)',
               (receipt['intake_id'], duty['set_id'], duty['piece_id'], json_text(receipt)))


def bind_intake_request(db, request_id, intake_id):
    db.execute('INSERT INTO intake_requests VALUES (?, ?)', (request_id, intake_id))


def save_production(db, intake_id, record):
    db.execute('INSERT INTO production VALUES (?, ?)', (intake_id, json_text(record)))


def load_production(db, intake_id):
    return _read(db, 'SELECT payload FROM production WHERE intake_id=?', (intake_id,))


def save_handoff(db, receipt):
    duty = receipt['duty']
    db.execute('INSERT INTO handoffs VALUES (?, ?, ?, ?)',
               (duty['set_id'], duty['piece_id'], receipt['intake_id'], json_text(receipt)))


def load_handoff(db, set_id, piece_id):
    return _read(db, 'SELECT payload FROM handoffs WHERE set_id=? AND piece_id=?', (set_id, piece_id))


def load_covered_meta(db, set_id, piece_id):
    row = db.execute('''SELECT evidence_id, intake_id, parent_handoff_id, decision_id, hole, translation
                        FROM covered_handoffs WHERE set_id=? AND piece_id=?''', (set_id, piece_id)).fetchone()
    if row is None:
        return None
    return {'evidence_id': row[0], 'intake_id': row[1], 'parent_handoff_id': row[2],
            'decision_id': row[3], 'hole': row[4], 'translation': json.loads(row[5])}


def load_covered_meta_by_set(db, set_id):
    row = db.execute('SELECT piece_id FROM covered_handoffs WHERE set_id=?', (set_id,)).fetchone()
    return None if row is None else row[0]


def save_covered_meta(db, set_id, piece_id, covered):
    db.execute('INSERT INTO covered_handoffs VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
               (set_id, piece_id, covered['evidence_id'], covered['intake_id'],
                covered['parent_handoff_id'], covered['decision_id'], covered['hole'],
                json_text(covered['translation'])))


def load_covered_events(db, set_id, piece_id):
    rows = db.execute('SELECT n, payload FROM covered_events WHERE set_id=? AND piece_id=? ORDER BY n',
                      (set_id, piece_id)).fetchall()
    return [json.loads(row[1]) for row in rows]


def save_covered_event(db, set_id, piece_id, n, digest, record):
    db.execute('INSERT INTO covered_events VALUES (?, ?, ?, ?, ?)',
               (set_id, piece_id, n, digest, json_text(record)))


def load_covered_event_digest(db, set_id, piece_id, n):
    row = db.execute('SELECT fingerprint FROM covered_events WHERE set_id=? AND piece_id=? AND n=?',
                     (set_id, piece_id, n)).fetchone()
    return None if row is None else row[0]


def load_covered_return(db, set_id, piece_id):
    row = db.execute('SELECT fingerprint, payload FROM covered_returns WHERE set_id=? AND piece_id=?',
                     (set_id, piece_id)).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


def save_covered_return(db, set_id, piece_id, digest, payload):
    db.execute('INSERT INTO covered_returns VALUES (?, ?, ?, ?)',
               (set_id, piece_id, digest, json_text(payload)))


def load_covered_request(db, request_id):
    row = db.execute('SELECT signature, payload FROM covered_requests WHERE request_id=?',
                     (request_id,)).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


def save_covered_request(db, request_id, signature, payload):
    db.execute('INSERT INTO covered_requests VALUES (?, ?, ?)', (request_id, signature, json_text(payload)))

