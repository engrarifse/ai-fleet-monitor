"""The history in one SQLite file: checks, answers, incidents and messages."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

TABLES = """
create table if not exists findings (id integer primary key, time text, name text, check_ text, state text, key text, facts text, detail text);
create index if not exists findings_name on findings (name, check_, id);
create table if not exists answers (id integer primary key, time text, name text, task text, right_ integer, why text, answer text);
create index if not exists answers_name on answers (name, id);
create table if not exists measures (id integer primary key, time text, name text, measure text, value real);
create index if not exists measures_name on measures (name, measure, id);
create table if not exists incidents (id integer primary key, name text, check_ text, level text, key text, facts text, detail text, opened text, closed text, cause text, told text);
create unique index if not exists one_open on incidents (name, check_) where closed is null;
create table if not exists notes (name text, field text, value text, time text, primary key (name, field));
create table if not exists beats (id integer primary key, time text, name text, ok integer, text text);
create table if not exists outbox (id integer primary key, time text, way text, person text, subject text, text text, html text, sent text, tries integer default 0, error text);
"""


def stamp(time):
    return time.astimezone(timezone.utc).isoformat(timespec="seconds")


def moment(text):
    return datetime.fromisoformat(text)


class Store:
    def __init__(self, path=":memory:"):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("pragma journal_mode = wal")
        self.db.executescript(TABLES)

    @contextmanager
    def together(self):
        """All or nothing. If the program stops in the middle, no half round stays in the file."""
        with self.lock:
            if self.db.in_transaction:
                yield
                return
            self.db.execute("begin immediate")
            try:
                yield
            except BaseException:
                self.db.execute("rollback")
                raise
            self.db.execute("commit")

    def rows(self, sql, *values):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, values)]

    def row(self, sql, *values):
        return next(iter(self.rows(sql, *values)), None)

    def do(self, sql, *values):
        with self.lock:
            return self.db.execute(sql, values).lastrowid

    def add(self, table, **values):
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in values.items()}
        return self.do(f"insert into {table} ({', '.join(values)}) values ({', '.join('?' * len(values))})", *values.values())

    def note(self, name, field):
        found = self.row("select value from notes where name = ? and field = ?", name, field)
        return found["value"] if found else None

    def set_note(self, name, field, value, time):
        self.do("insert into notes values (?, ?, ?, ?) on conflict do update set value = excluded.value, time = excluded.time", name, field, value, stamp(time))

    def since(self, name):
        """After an intended change, a person accepts the new state. Older values do not count any more."""
        return self.note(name, "accepted") or ""

    def values(self, name, measure):
        return [r["value"] for r in self.rows("select value from measures where name = ? and measure = ? and time > ? order by id", name, measure, self.since(name))]

    def accept(self, name, time):
        with self.together():
            self.set_note(name, "accepted", stamp(time), time)
            self.do("delete from notes where name = ? and field in ('version', 'tools')", name)

    def clean(self, before):
        """Old answers can hold text of an agent, so they are deleted. Incidents stay."""
        with self.together():
            for table in ("findings", "answers", "beats", "outbox"):
                self.do(f"delete from {table} where time < ?" + (" and sent is not null" if table == "outbox" else ""), stamp(before))
