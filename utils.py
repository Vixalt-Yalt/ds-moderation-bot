"""Общие утилиты ArkStorage: whitelist, парсинг аргументов, помощники."""
from __future__ import annotations

import re
from typing import Optional

import discord
from discord.ext import commands

from config import WHITELIST_PATH

# ---------------------------------------------------------------------------
# Whitelist
# ---------------------------------------------------------------------------

def load_whitelist_ids() -> list[int]:
    if not WHITELIST_PATH.exists():
        WHITELIST_PATH.write_text(
            "# ArkStorage — whitelist администраторов\n"
            "# По одному Discord ID на строку.\n",
            encoding="utf-8",
        )
        return []
    ids: list[int] = []
    for line in WHITELIST_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.isdigit():
            uid = int(line)
            if uid not in ids:
                ids.append(uid)
    return ids


def _save_whitelist_ids(ids: list[int]) -> None:
    lines = [
        "# ArkStorage — whitelist администраторов",
        "# По одному Discord ID на строку. Строки с \"#\" игнорируются.",
    ]
    lines += [str(uid) for uid in ids]
    WHITELIST_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def is_whitelisted(user_id: int) -> bool:
    return user_id in load_whitelist_ids()


def whitelist_add(user_id: int) -> bool:
    ids = load_whitelist_ids()
    if user_id in ids:
        return False
    ids.append(user_id)
    _save_whitelist_ids(ids)
    return True


def whitelist_remove(user_id: int) -> bool:
    ids = load_whitelist_ids()
    if user_id not in ids:
        return False
    ids.remove(user_id)
    _save_whitelist_ids(ids)
    return True


# ---------------------------------------------------------------------------
# Проверка доступа (владелец бота или ID в whitelist)
# ---------------------------------------------------------------------------

async def has_admin_rights(ctx: commands.Context) -> bool:
    if ctx.guild is None:
        return False
    try:
        if await ctx.bot.is_owner(ctx.author):
            return True
    except Exception:
        pass
    return is_whitelisted(ctx.author.id)


async def admin_cog_check(ctx: commands.Context) -> bool:
    return await has_admin_rights(ctx)


# ---------------------------------------------------------------------------
# Регулярки
# ---------------------------------------------------------------------------

USER_MENTION_RE = re.compile(r"^<@!?(\d+)>$")
CHANNEL_MENTION_RE = re.compile(r"^<#(\d+)>$")
ROLE_MENTION_RE = re.compile(r"^<@&(\d+)>$")
CUSTOM_EMOJI_RE = re.compile(r"^<(a?):([\w~]+):(\d+)>$")
LINE_COLOR_RE = re.compile(
    r"^[ \t]*!line[ \t]+#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})[ \t]*$", re.MULTILINE
)
DURATION_TOKEN_RE = re.compile(r"^(\d{1,12})(mo|s|m|h|d|w|y)$", re.IGNORECASE)

DURATION_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
    "mo": 2592000,   # 30 дней
    "y": 31536000,   # 365 дней
}

_UNITS_HUMAN = [
    (31536000, ("год", "года", "лет")),
    (2592000, ("месяц", "месяца", "месяцев")),
    (604800, ("неделя", "недели", "недель")),
    (86400, ("день", "дня", "дней")),
    (3600, ("час", "часа", "часов")),
    (60, ("минута", "минуты", "минут")),
    (1, ("секунда", "секунды", "секунд")),
]


def parse_duration_arg(token: str) -> tuple[Optional[int], bool]:
    """'1d' -> (86400, True); 'all'/'0'/'inf' -> (None, True); мусор -> (None, False)."""
    token = token.strip().lower()
    if token in {"all", "inf", "infinite", "0", "навсегда", "бесконечно"}:
        return None, True
    total = 0
    for part in re.findall(r"\d+\s*[a-zA-Zа-яА-Я]+", token):
        match = DURATION_TOKEN_RE.match(part.replace(" ", ""))
        if not match:
            return None, False
        total += int(match.group(1)) * DURATION_SECONDS[match.group(2).lower()]
    if total <= 0:
        return None, False
    return total, True


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def humanize_duration(seconds: int) -> str:
    """86400 -> '1 день', 90060 -> '1 день 1 час ...' (до 3 частей)."""
    parts: list[str] = []
    rest = int(seconds)
    for secs, (one, few, many) in _UNITS_HUMAN:
        if rest >= secs:
            count, rest = divmod(rest, secs)
            parts.append(f"{count} {plural(count, one, few, many)}")
    if not parts:
        return "0 секунд"
    return " ".join(parts[:3])


def split_duration_reason(text: str) -> tuple[Optional[int], Optional[str]]:
    """Разбирает хвост команды: '{срок} {причина}' -> (секунды | None, причина | None)."""
    tokens = text.split()
    total = 0
    i = 0
    while i < len(tokens):
        m = DURATION_TOKEN_RE.match(tokens[i])
        if not m:
            break
        total += int(m.group(1)) * DURATION_SECONDS[m.group(2).lower()]
        i += 1
    reason = " ".join(tokens[i:]).strip() or None
    if i == 0:
        return None, reason
    return total, reason


# ---------------------------------------------------------------------------
# Парсинг целей (юзер / канал / роль / эмодзи)
# ---------------------------------------------------------------------------

async def resolve_target_user(
    ctx: commands.Context, token: Optional[str]
) -> Optional[discord.abc.User]:
    """@упоминание, ID или ответ на сообщение."""
    if token is None and ctx.message.reference is not None:
        resolved = ctx.message.reference.resolved
        if isinstance(resolved, discord.Message):
            return resolved.author
        try:
            msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
            return msg.author
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    if not token:
        return None
    m = USER_MENTION_RE.match(token.strip())
    uid: Optional[int] = None
    if m:
        uid = int(m.group(1))
    elif token.strip().isdigit():
        uid = int(token.strip())
    if uid is None:
        return None
    if ctx.guild is not None:
        member = ctx.guild.get_member(uid)
        if member is None:
            try:
                member = await ctx.guild.fetch_member(uid)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None
        if member is not None:
            return member
    try:
        return await ctx.bot.fetch_user(uid)
    except (discord.NotFound, discord.HTTPException):
        return None


def parse_channel_id(token: str) -> Optional[int]:
    token = token.strip()
    m = CHANNEL_MENTION_RE.match(token)
    if m:
        return int(m.group(1))
    if token.isdigit():
        return int(token)
    return None


def parse_role_id(token: str) -> Optional[int]:
    token = token.strip()
    m = ROLE_MENTION_RE.match(token)
    if m:
        return int(m.group(1))
    if token.isdigit():
        return int(token)
    return None


async def resolve_text_channel(
    ctx: commands.Context, token: Optional[str], allow_here: bool = True
) -> Optional[discord.TextChannel]:
    """#упоминание, ID или 'здесь'."""
    if token is None:
        return None
    if allow_here and token.strip().lower() in {"здесь", "here"}:
        return ctx.channel  # type: ignore[return-value]
    cid = parse_channel_id(token)
    if cid is None or ctx.guild is None:
        return None
    ch = ctx.guild.get_channel(cid)
    if isinstance(ch, discord.TextChannel):
        return ch
    try:
        fetched = await ctx.bot.fetch_channel(cid)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return None
    return fetched if isinstance(fetched, discord.TextChannel) else None


def build_emoji(token: str):
    """Строит PartialEmoji для кастомного эмодзи или возвращает unicode-строку."""
    m = CUSTOM_EMOJI_RE.match(token.strip())
    if m:
        return discord.PartialEmoji(
            name=m.group(2), id=int(m.group(3)), animated=bool(m.group(1))
        )
    return token.strip()


def parse_emoji_role_pairs(text: str) -> list[tuple[str, int]]:
    """'😀 - @Role 🔥 - 123' -> [("😀", role_id), ("🔥", 123)]."""
    tokens = text.split()
    pairs: list[tuple[str, int]] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        matched = False
        if "-" in tok and not tok.startswith("<@"):
            head, _, tail = tok.partition("-")
            if head and tail:
                rid = parse_role_id(tail)
                if rid is not None:
                    pairs.append((head, rid))
                    i += 1
                    matched = True
            elif head and not tail and i + 1 < len(tokens):
                rid = parse_role_id(tokens[i + 1])
                if rid is not None:
                    pairs.append((head, rid))
                    i += 2
                    matched = True
        if not matched and tok != "-" and i + 2 < len(tokens) and tokens[i + 1] == "-":
            rid = parse_role_id(tokens[i + 2])
            if rid is not None:
                pairs.append((tok, rid))
                i += 3
                matched = True
        if not matched:
            i += 1
    return pairs


# ---------------------------------------------------------------------------
# !line #HEX — цветная линия слева (embed)
# ---------------------------------------------------------------------------

def extract_line_color(text: str) -> tuple[str, Optional[int]]:
    """Вырезает строку '!line #HEX' и возвращает (текст_без_нее, цвет | None)."""
    found: list[int] = []

    def _repl(match: re.Match) -> str:
        hex_val = match.group(1)
        if len(hex_val) == 3:
            hex_val = "".join(c * 2 for c in hex_val)
        found.append(int(hex_val, 16))
        return ""

    cleaned = LINE_COLOR_RE.sub(_repl, text)
    # Убираем пустые строки, оставшиеся от удалённой строки !line
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip("\n")
    return (cleaned, found[0] if found else None)


# ---------------------------------------------------------------------------
# Вложения / поиск сообщений
# ---------------------------------------------------------------------------

async def attachments_to_files(message: discord.Message, limit: int = 10) -> list[discord.File]:
    files: list[discord.File] = []
    for attachment in message.attachments[:limit]:
        try:
            files.append(await attachment.to_file())
        except (discord.HTTPException, discord.NotFound):
            continue
    return files


async def find_message(guild: discord.Guild, message_id: int) -> Optional[discord.Message]:
    """Ищет сообщение по ID во всех текстовых каналах и ветках сервера."""
    me = guild.me
    channels: list[discord.abc.Messageable] = list(guild.text_channels) + list(guild.threads)
    for channel in channels:
        try:
            perms = channel.permissions_for(me)
            if not (perms.view_channel and perms.read_message_history):
                continue
        except Exception:
            continue
        try:
            return await channel.fetch_message(message_id)
        except discord.NotFound:
            continue
        except (discord.Forbidden, discord.HTTPException):
            continue
    return None
