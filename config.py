from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

load_dotenv(BASE_DIR / ".env")

DISCORD_TOKEN: str = os.getenv("DISCORD_TOKEN", "").strip()
BOT_PREFIX: str = os.getenv("BOT_PREFIX", "!").strip() or "!"

DB_PATH = DATA_DIR / "arkstorage.db"
WHITELIST_PATH = BASE_DIR / "whitelist.txt"

BOT_NAME = "ArkStorage"
