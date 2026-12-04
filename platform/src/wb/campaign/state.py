"""Durable schedule, attempt ownership and evidence references."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import socket
import sqlite3

from wb.benchmark.plan_io import encode, file_record
from wb.campaign.protocol import CLASSIFIER_VERSION, VERSION
from wb.runtime.host import RuntimeFailure

CAMPAIGN_SOCKET = "\0web-benchmark-campaign"

SCHEMA = """
CREATE TABLE campaign (manifest TEXT NOT NULL);
CREATE TABLE schedule (
    id INTEGER PRIMARY KEY,
    pass TEXT NOT NULL,
    block INTEGER NOT NULL,
    entry TEXT NOT NULL,
    allocation TEXT NOT NULL,
    rate INTEGER NOT NULL,
    skip TEXT
);
CREATE TABLE attempts (
    id TEXT PRIMARY KEY,
    slot INTEGER NOT NULL REFERENCES schedule(id),
    replaces TEXT UNIQUE REFERENCES attempts(id),
    session TEXT NOT NULL,
    started TEXT NOT NULL,
    finished TEXT,
    attribution TEXT,
    evidence TEXT
);
CREATE UNIQUE INDEX originals ON attempts(slot) WHERE replaces IS NULL;
CREATE TABLE milestones (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def utc_now():
    return datetime.now(UTC).isoformat()


@contextmanager
def campaign_lock():
    with socket.socket(socket.AF_UNIX) as lock:
        try:
            lock.bind(CAMPAIGN_SOCKET)
        except OSError as error:
            raise RuntimeFailure("another wb campaign holds the host lock") from error
        yield


def private_directory(path):
    info = path.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077 or not path.is_dir():
        raise ValueError("campaign directory must be private and owned by the current user (mode 0700)")


@contextmanager
def open_state(path, *, manifest=None):
    if manifest is not None:
        path.mkdir(mode=0o700, parents=True)
    private_directory(path)
    with closing(sqlite3.connect(f"{(path / 'campaign.sqlite3').as_uri()}?mode={'rwc' if manifest else 'rw'}",
                                 uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        if manifest is not None:
            connection.executescript(SCHEMA)
            with connection:
                connection.execute("INSERT INTO campaign VALUES (?)", (encode(manifest),))
        state = State(path, connection)
        if (state.manifest["protocolVersion"], state.manifest["classifierVersion"]) != (VERSION, CLASSIFIER_VERSION):
            raise ValueError("campaign protocol or classifier version differs from this checkout")
        yield state


class State:
    def __init__(self, path, connection):
        self.directory = path
        self.db = connection
        self.manifest = json.loads(connection.execute("SELECT manifest FROM campaign").fetchone()[0])

    def milestone(self, name):
        row = self.db.execute("SELECT value FROM milestones WHERE name=?", (name,)).fetchone()
        return json.loads(row["value"]) if row else None

    def seal(self, name, value, slots=()):
        with self.db:
            self.db.execute("INSERT INTO milestones VALUES (?, ?)", (name, encode(value)))
            for slot in slots:
                self.schedule(*slot)

    def schedule(self, kind, block, entry, allocation, rate, skip=None):
        row = self.db.execute(
            "INSERT INTO schedule(pass, block, entry, allocation, rate, skip) VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
            (kind, block, entry, allocation, rate, skip),
        ).fetchone()
        return dict(row)

    def slots(self, kind):
        return [dict(row) for row in self.db.execute("SELECT * FROM schedule WHERE pass=? ORDER BY id", (kind,))]

    def attempts(self, slot):
        return [dict(row) for row in self.db.execute("SELECT * FROM attempts WHERE slot=? ORDER BY rowid", (slot,))]

    def unfinished(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM attempts WHERE finished IS NULL ORDER BY rowid")]

    def begin(self, slot, session, replaces=None):
        identity = os.urandom(12).hex()
        with self.db:
            row = self.db.execute(
                "INSERT INTO attempts (id, slot, session, replaces, started) VALUES (?, ?, ?, ?, ?) RETURNING *",
                (identity, slot["id"], session, replaces, utc_now()),
            ).fetchone()
        return dict(row)

    def finish(self, attempt, evidence, result):
        with self.db:
            self.db.execute("UPDATE attempts SET finished=?, attribution=?, evidence=? WHERE id=? AND finished IS NULL",
                            (utc_now(), result.attribution, encode(file_record(evidence)), attempt["id"]))

    def outcome(self, attempt):
        path = self.directory / "attempts" / attempt["id"] / "evidence.json"
        if file_record(path) != json.loads(attempt["evidence"]):
            raise ValueError(f"attempt {attempt['id']} evidence checksum mismatch")
        return json.loads(path.read_text())["classification"]


def write_record(path, value):
    """Commit the evidence before SQLite points at it, including on a power loss."""
    temporary = path.with_suffix(".partial")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fsync_directory(path.parent)


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def artifact_records(directory):
    excluded = {"evidence.json", "evidence.partial"}
    artifacts = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file() and path.name not in excluded and path.suffix != ".log":
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
            artifacts[str(path.relative_to(directory))] = file_record(path)
    for path in sorted((path for path in directory.rglob("*") if path.is_dir()), reverse=True):
        fsync_directory(path)
    fsync_directory(directory.parent)
    return artifacts
