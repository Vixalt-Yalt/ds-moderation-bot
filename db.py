"""Хранилище данных ArkStorage (SQLite через aiosqlite)."""
from __future__ import annotations

import aiosqlite

from config import DB_PATH

_conn: aiosqlite.Connection | None = None

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS welcomes (
    name        TEXT PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    content     TEXT NOT NULL,
    files_token TEXT,
    created_by  INTEGER NOT NULL,
    created_at  INTEGER NOT NULL
);

-- Содержимое кнопок [btn=ctxt] и списков [list=...] (persistent после рестарта)
CREATE TABLE IF NOT EXISTS rich_payloads (
    token      TEXT PRIMARY KEY,
    body       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS rich_files (
    token    TEXT NOT NULL,
    filename TEXT NOT NULL,
    data     BLOB NOT NULL,
    PRIMARY KEY (token, filename)
);

-- Картинки пунктов списка, загруженные как эмодзи приложения
CREATE TABLE IF NOT EXISTS emoji_cache (
    hash       TEXT PRIMARY KEY,
    emoji_id   INTEGER NOT NULL,
    emoji_name TEXT NOT NULL,
    animated   INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS autoroles (
    name       TEXT PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    role_id    INTEGER NOT NULL,
    created_by INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_autoroles_guild ON autoroles(guild_id);

CREATE TABLE IF NOT EXISTS invites (
    code       TEXT PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    url        TEXT NOT NULL,
    max_age    INTEGER NOT NULL,
    max_uses   INTEGER NOT NULL,
    created_by INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_boards (
    guild_id           INTEGER NOT NULL,
    name               TEXT NOT NULL,
    panel_channel_id   INTEGER NOT NULL,
    panel_message_id   INTEGER NOT NULL,
    active_category_id INTEGER NOT NULL,
    closed_category_id INTEGER NOT NULL,
    log_channel_id     INTEGER,
    counter            INTEGER NOT NULL DEFAULT 0,
    created_by         INTEGER NOT NULL,
    created_at         INTEGER NOT NULL,
    PRIMARY KEY (guild_id, name)
);
CREATE INDEX IF NOT EXISTS idx_boards_panel ON ticket_boards(panel_message_id);

CREATE TABLE IF NOT EXISTS tickets (
    channel_id INTEGER PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    board_name TEXT NOT NULL,
    creator_id INTEGER NOT NULL,
    number     INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    created_at INTEGER NOT NULL,
    closed_at  INTEGER
);

CREATE TABLE IF NOT EXISTS eroles (
    message_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    guild_id   INTEGER NOT NULL,
    emoji      TEXT NOT NULL,
    role_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (message_id, emoji)
);

CREATE TABLE IF NOT EXISTS punishments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    type         TEXT NOT NULL,          -- 'ban' | 'mute' | 'kick'
    reason       TEXT,
    moderator_id INTEGER NOT NULL,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER,                -- NULL = навсегда / мгновенно
    active       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_punishments_expiry ON punishments(active, expires_at);
CREATE INDEX IF NOT EXISTS idx_punishments_user ON punishments(guild_id, user_id, type, active);

CREATE TABLE IF NOT EXISTS mute_roles (
    guild_id INTEGER PRIMARY KEY,
    role_id  INTEGER NOT NULL
);
"""


async def init() -> None:
    global _conn
    _conn = await aiosqlite.connect(DB_PATH, isolation_level=None)
    _conn.row_factory = aiosqlite.Row
    await _conn.executescript(SCHEMA)


def get_db() -> aiosqlite.Connection:
    if _conn is None:
        raise RuntimeError("База данных не инициализирована (вызовите db.init()).")
    return _conn


async def close() -> None:
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None
