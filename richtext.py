"""ArkStorage — разметка сообщений: !line, [btn={...}{...}], [list=...], file=, icfile=, thfile=, [user].

Поддерживается во всех публикациях: !post, !edit-post, !welcome, !forum.
Компоненты persistent: работают после перезапуска бота (DynamicItem + SQLite).
"""
from __future__ import annotations

import hashlib
import io
import re
import time
from dataclasses import dataclass, field
from typing import Optional

import discord

from db import get_db
from utils import extract_line_color

try:  # Pillow используется для подгонки картинок под лимиты эмодзи Discord
    from PIL import Image

    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False

MAX_FILE_BYTES = 7 * 1024 * 1024     # крупнее не кешируем для кнопок/списков
MAX_EMOJI_BYTES = 256 * 1024         # лимит Discord на эмодзи
EMOJI_SIZE = 128

BTN_TOKEN_TEMPLATE = r"mlrc:(?P<token>[0-9a-f]{4,24})"
SEL_TOKEN_TEMPLATE = r"mlrcs:(?P<token>[0-9a-f]{4,24})"

# file=имя.png  и  [file=имя.png]
FILE_REF_RE = re.compile(
    r"\[\s*file\s*=\s*([^\]\n]{1,160}?)\s*\]|(?<![\w=])file\s*=\s*([^\s\]\n]{1,160})",
    re.IGNORECASE,
)
# icfile=имя.png и [icfile=имя.png] — большая картинка (шапка)
ICFILE_RE = re.compile(
    r"\[\s*icfile\s*=\s*([^\]\n]{1,160}?)\s*\]|(?<![\w=])icfile\s*=\s*([^\s\]\n]{1,160})",
    re.IGNORECASE,
)
# thfile=имя.png и [thfile=имя.png] — миниатюра в углу
THFILE_RE = re.compile(
    r"\[\s*thfile\s*=\s*([^\]\n]{1,160}?)\s*\]|(?<![\w=])thfile\s*=\s*([^\s\]\n]{1,160})",
    re.IGNORECASE,
)
# emoji=🔥 или emoji=<:name:id>
EMOJI_REF_RE = re.compile(
    r"\[\s*emoji\s*=\s*([^\]\n]{1,160}?)\s*\]|(?<![\w=])emoji\s*=\s*([^\s\]\n]{1,160})",
    re.IGNORECASE,
)

BLOCK_RE = re.compile(r"\[(btn|list)=", re.IGNORECASE)
MENTION_RE = re.compile(r"<@!?\d+>|<@&\d+>|@everyone|@here")
HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
BRACE_RE = re.compile(r"\{([^{}]*)\}")

OPT_LABEL_RE = re.compile(r"^\s*(\d{1,2})[.)]\s*(.+?)\s*$")
OPT_HANDLER_RE = re.compile(r"^\s*(\d{1,2})\s*=\s*(url|ctxt)\s*:?\s*(.*)$", re.IGNORECASE)
EMOJI_NAME_RE = re.compile(r"[^A-Za-z0-9_]")

DEFAULT_CTXT_LABEL = "Нажмите здесь"
DEFAULT_URL_LABEL = "Открыть ссылку"

_STYLE_COLORS = [
    (0x5865F2, discord.ButtonStyle.primary),
    (0x4F545C, discord.ButtonStyle.secondary),
    (0x57F287, discord.ButtonStyle.success),
    (0xED4245, discord.ButtonStyle.danger),
]


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------

def parse_hex(value: str) -> Optional[int]:
    match = HEX_RE.match(value.strip())
    if not match:
        return None
    raw = match.group(1)
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    return int(raw, 16)


def nearest_button_style(color: Optional[int]) -> discord.ButtonStyle:
    """Discord поддерживает 4 цвета кнопок — подбираем ближайший к HEX."""
    if color is None:
        return discord.ButtonStyle.primary
    r, g, b = (color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF
    best, best_dist = discord.ButtonStyle.primary, float("inf")
    for ref, style in _STYLE_COLORS:
        rr, rg, rb = (ref >> 16) & 0xFF, (ref >> 8) & 0xFF, ref & 0xFF
        dist = (r - rr) ** 2 + (g - rg) ** 2 + (b - rb) ** 2
        if dist < best_dist:
            best_dist, best = dist, style
    return best


def _match_bracket(text: str, start: int) -> int:
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _cleanup(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _ref_name(match: re.Match) -> str:
    return (match.group(1) or match.group(2) or "").strip()


def normalize_file_refs(text: str, names: list[str]) -> str:
    """file=2 -> file=picture.png (по порядку вложений команды, 1-based)."""
    def repl(match: re.Match) -> str:
        ref = _ref_name(match)
        if ref.isdigit():
            idx = int(ref) - 1
            if 0 <= idx < len(names):
                prefix = "icfile" if "icfile" in match.group(0).lower() else (
                    "thfile" if "thfile" in match.group(0).lower() else "file"
                )
                return f"{prefix}={names[idx]}"
        return match.group(0)

    # Обрабатываем все три типа сразу, чтобы не сломать порядок
    text = ICFILE_RE.sub(repl, text)
    text = THFILE_RE.sub(repl, text)
    text = FILE_REF_RE.sub(repl, text)
    return text


def referenced_files(text: str) -> set[str]:
    """Все файлы, упомянутые в тексте, включая вложенные блоки."""
    refs = set()
    for regex in (FILE_REF_RE, ICFILE_RE, THFILE_RE):
        for m in regex.finditer(text):
            name = _ref_name(m)
            if name:
                refs.add(name)
    return refs


# ---------------------------------------------------------------------------
# Спецификации блоков
# ---------------------------------------------------------------------------

@dataclass
class ButtonSpec:
    kind: str                      # 'url' | 'ctxt'
    label: str
    url: Optional[str] = None
    body: str = ""
    color: Optional[int] = None
    emoji: Optional[str] = None


@dataclass
class OptionSpec:
    index: int
    label: str
    description: str = ""
    kind: Optional[str] = None     # 'url' | 'ctxt' | None
    url: Optional[str] = None
    body: str = ""
    image: Optional[str] = None    # имя файла-картинки для пункта
    emoji: Optional[str] = None    # эмодзи для пункта


@dataclass
class ListSpec:
    placeholder: str
    options: list[OptionSpec] = field(default_factory=list)
    raw: str = ""


@dataclass
class _HeaderState:
    label: Optional[str] = None
    kind: Optional[str] = None
    color: Optional[int] = None
    emoji: Optional[str] = None


def _apply_kv(token: str, state: _HeaderState) -> bool:
    """Обрабатывает 'color=#HEX' / 'emoji=🔥' / 'label=Текст'. True — если распознано."""
    key, sep, value = token.partition("=")
    if not sep:
        return False
    key, value = key.strip().lower(), value.strip()
    if key == "color":
        state.color = parse_hex(value) if value else None
        return True
    if key == "emoji":
        state.emoji = value or None
        return True
    if key in {"label", "text", "name"}:
        state.label = value or state.label
        return True
    return False


def _parse_button_header(after: str) -> _HeaderState:
    """Разбирает '{Название}{ctxt}{#HEX}' (новый синтаксис) или 'ctxt:color=#HEX' (старый)."""
    state = _HeaderState()
    groups = [g.strip() for g in BRACE_RE.findall(after)]

    if groups:
        for group in groups:
            if not group:
                continue
            parts = [p.strip() for p in group.split(":") if p.strip()]
            head = parts[0].lower() if parts else ""
            if head in {"url", "ctxt"} and state.kind is None:
                state.kind = head
                for extra in parts[1:]:
                    _apply_kv(extra, state)
                continue
            if _apply_kv(group, state):
                continue
            color = parse_hex(group)
            if color is not None and state.color is None:
                state.color = color
                continue
            if state.label is None:
                state.label = group
        return state

    # Обратная совместимость: btn=ctxt:color=#HEX
    parts = [p.strip() for p in after.split(":") if p.strip()]
    if parts:
        head = parts[0].lower()
        if head in {"url", "ctxt"}:
            state.kind = head
        for extra in parts[1:]:
            _apply_kv(extra, state)
    return state


def _parse_button(inner: str) -> Optional[ButtonSpec]:
    header, _, body = inner.partition("\n")
    state = _parse_button_header(header.partition("=")[2].strip())
    if state.kind not in {"url", "ctxt"}:
        return None

    if state.kind == "url":
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if not lines:
            return None
        url = lines[0].strip("<>")
        if not re.match(r"^https?://", url, re.IGNORECASE):
            url = "https://" + url.lstrip("/")
        label = state.label
        if not label and len(lines) > 1:
            label = lines[1]
        if not label:
            label = re.sub(r"^https?://(www\.)?", "", url).split("/")[0] or DEFAULT_URL_LABEL
        return ButtonSpec(
            kind="url", label=label[:80], url=url, color=state.color, emoji=state.emoji
        )

    return ButtonSpec(
        kind="ctxt",
        label=(state.label or DEFAULT_CTXT_LABEL)[:80],
        body=body.strip("\n"),
        color=state.color,
        emoji=state.emoji,
    )


def _split_option_icon(text: str) -> tuple[str, Optional[str], Optional[str]]:
    """Извлекает file= или emoji= из строки названия.
    Возвращает (очищенное_название, имя_файла, эмодзи)."""
    image: Optional[str] = None
    emoji: Optional[str] = None

    def file_repl(match: re.Match) -> str:
        nonlocal image
        if image is None:
            image = _ref_name(match)
        return ""

    def emoji_repl(match: re.Match) -> str:
        nonlocal emoji
        if emoji is None:
            emoji = _ref_name(match)
        return ""

    cleaned = FILE_REF_RE.sub(file_repl, text, count=1)
    cleaned = EMOJI_REF_RE.sub(emoji_repl, cleaned, count=1)
    return cleaned.strip(" \t-—:"), image, emoji


def parse_list_inner(inner: str) -> ListSpec:
    """Разбирает содержимое блока [list=...] в структуру выпадающего списка."""
    placeholder, _, rest = inner.partition("\n")
    placeholder = placeholder.partition("=")[2].strip() or "Выберите вариант"
    spec = ListSpec(placeholder=placeholder[:150], raw=inner)

    by_index: dict[int, OptionSpec] = {}
    order: list[int] = []
    current: Optional[OptionSpec] = None
    desc_buffer: list[str] = []

    def flush_description() -> None:
        nonlocal desc_buffer
        if current is not None and desc_buffer:
            text = "\n".join(desc_buffer).strip()
            current.description = (
                f"{current.description}\n{text}".strip() if current.description else text
            )
        desc_buffer = []

    def ensure_option(idx: int) -> OptionSpec:
        option = by_index.get(idx)
        if option is None:
            option = OptionSpec(index=idx, label=f"Вариант {idx}")
            by_index[idx] = option
            order.append(idx)
        return option

    i, length = 0, len(rest)
    while i < length:
        newline = rest.find("\n", i)
        line_end = length if newline == -1 else newline
        line = rest[i:line_end]

        handler = OPT_HANDLER_RE.match(line)
        if handler:
            flush_description()
            current = None
            idx, kind = int(handler.group(1)), handler.group(2).lower()
            tail = handler.group(3).strip()
            body, next_pos = "", line_end + 1

            if tail.startswith("["):
                bracket = rest.index("[", i)
                close = _match_bracket(rest, bracket)
                if close != -1:
                    body, next_pos = rest[bracket + 1 : close], close + 1
            elif tail:
                body = tail
            else:
                probe = line_end + 1
                while probe < length and rest[probe] in " \t\r\n":
                    probe += 1
                if probe < length and rest[probe] == "[":
                    close = _match_bracket(rest, probe)
                    if close != -1:
                        body, next_pos = rest[probe + 1 : close], close + 1
                else:
                    nxt = rest.find("\n", probe)
                    nxt = length if nxt == -1 else nxt
                    body, next_pos = rest[probe:nxt], nxt + 1

            option = ensure_option(idx)
            option.kind = kind
            if kind == "url":
                url = body.strip().strip("<>")
                if url and not re.match(r"^https?://", url, re.IGNORECASE):
                    url = "https://" + url.lstrip("/")
                option.url = url
            else:
                option.body = body.strip("\n")
            i = next_pos
            continue

        label_match = OPT_LABEL_RE.match(line)
        if label_match:
            flush_description()
            idx = int(label_match.group(1))
            label, image, emoji = _split_option_icon(label_match.group(2))
            option = ensure_option(idx)
            option.label = label or option.label
            if image:
                option.image = image
            if emoji:
                option.emoji = emoji
            current = option
        elif line.strip():
            desc_buffer.append(line.strip())
        i = line_end + 1

    flush_description()
    spec.options = [by_index[idx] for idx in order]
    return spec


def parse_blocks(text: str) -> tuple[str, list[ButtonSpec | ListSpec]]:
    """Вырезает блоки [btn=...] / [list=...]: возвращает (текст без блоков, блоки)."""
    specs: list[ButtonSpec | ListSpec] = []
    out: list[str] = []
    pos = 0
    while True:
        match = BLOCK_RE.search(text, pos)
        if not match:
            out.append(text[pos:])
            break
        start = match.start()
        close = _match_bracket(text, start)
        if close == -1:
            out.append(text[pos:])
            break
        inner, kind = text[start + 1 : close], match.group(1).lower()
        spec: Optional[ButtonSpec | ListSpec]
        spec = _parse_button(inner) if kind == "btn" else parse_list_inner(inner)
        if spec is not None and (isinstance(spec, ButtonSpec) or spec.options):
            specs.append(spec)
            out.append(text[pos:start])
        else:
            out.append(text[pos : close + 1])
        pos = close + 1
    return "".join(out), specs


# ---------------------------------------------------------------------------
# Хранилище payload'ов
# ---------------------------------------------------------------------------

async def register_body(body: str, files_map: dict[str, bytes]) -> str:
    """Сохраняет содержимое кнопки/списка и все файлы, упомянутые внутри (включая вложенные)."""
    token = hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]
    db = get_db()
    await db.execute(
        "INSERT INTO rich_payloads (token, body, created_at) VALUES (?, ?, ?) "
        "ON CONFLICT(token) DO UPDATE SET body = excluded.body",
        (token, body, int(time.time())),
    )
    for name in referenced_files(body):
        data = files_map.get(name)
        if data is not None and len(data) <= MAX_FILE_BYTES:
            await db.execute(
                "INSERT INTO rich_files (token, filename, data) VALUES (?, ?, ?) "
                "ON CONFLICT(token, filename) DO UPDATE SET data = excluded.data",
                (token, name, data),
            )
    return token


async def load_payload(token: str) -> tuple[Optional[str], dict[str, bytes]]:
    db = get_db()
    async with db.execute("SELECT body FROM rich_payloads WHERE token = ?", (token,)) as cur:
        row = await cur.fetchone()
    if row is None:
        return None, {}
    async with db.execute(
        "SELECT filename, data FROM rich_files WHERE token = ?", (token,)
    ) as cur:
        files = {r["filename"]: bytes(r["data"]) for r in await cur.fetchall()}
    return row["body"], files


# ---------------------------------------------------------------------------
# Картинки пунктов списка -> эмодзи приложения
# ---------------------------------------------------------------------------

def _prepare_emoji_bytes(data: bytes) -> Optional[bytes]:
    """Подгоняет картинку под лимиты Discord (128x128, <=256 КБ)."""
    if HAS_PIL:
        try:
            with Image.open(io.BytesIO(data)) as image:
                image = image.convert("RGBA")
                image.thumbnail((EMOJI_SIZE, EMOJI_SIZE), Image.LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, format="PNG", optimize=True)
                result = buffer.getvalue()
            if len(result) <= MAX_EMOJI_BYTES:
                return result
        except Exception:
            pass
    return data if len(data) <= MAX_EMOJI_BYTES else None


async def emoji_for_image(
    client: Optional[discord.Client], filename: str, data: bytes
) -> Optional[discord.PartialEmoji]:
    """Загружает картинку как эмодзи приложения (с кешем) — показывается слева в пункте."""
    if client is None or not data:
        return None
    digest = hashlib.sha1(data).hexdigest()
    db = get_db()
    async with db.execute(
        "SELECT emoji_id, emoji_name, animated FROM emoji_cache WHERE hash = ?", (digest,)
    ) as cur:
        row = await cur.fetchone()
    if row is not None:
        return discord.PartialEmoji(
            name=row["emoji_name"], id=row["emoji_id"], animated=bool(row["animated"])
        )

    payload = _prepare_emoji_bytes(data)
    if payload is None:
        return None
    base = EMOJI_NAME_RE.sub("", filename.rsplit(".", 1)[0])[:20]
    name = f"ml_{base}_{digest[:8]}" if base else f"ml_{digest[:12]}"
    try:
        emoji = await client.create_application_emoji(name=name[:32], image=payload)
    except (discord.HTTPException, discord.Forbidden, AttributeError):
        return None

    await db.execute(
        "INSERT INTO emoji_cache (hash, emoji_id, emoji_name, animated, created_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(hash) DO NOTHING",
        (digest, emoji.id, emoji.name, int(emoji.animated), int(time.time())),
    )
    return discord.PartialEmoji(name=emoji.name, id=emoji.id, animated=emoji.animated)


# ---------------------------------------------------------------------------
# Persistent-компоненты
# ---------------------------------------------------------------------------

class RichButton(discord.ui.DynamicItem[discord.ui.Button], template=BTN_TOKEN_TEMPLATE):
    """Кнопка [btn={Название}{ctxt}] — показывает скрытое сообщение только нажавшему."""

    def __init__(self, item: discord.ui.Button, token: str) -> None:
        super().__init__(item)
        self.token = token

    @classmethod
    def create(
        cls,
        token: str,
        label: str,
        style: discord.ButtonStyle,
        emoji: Optional[str] = None,
    ) -> "RichButton":
        button: discord.ui.Button = discord.ui.Button(
            label=label[:80] or DEFAULT_CTXT_LABEL,
            style=style,
            custom_id=f"mlrc:{token}",
            emoji=emoji or None,
        )
        return cls(button, token)

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /) -> "RichButton":
        return cls(item, match["token"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await send_payload(interaction, self.token)


class RichSelect(discord.ui.DynamicItem[discord.ui.Select], template=SEL_TOKEN_TEMPLATE):
    """Выпадающий список [list=...] — вариант ведёт на ссылку или скрытое сообщение."""

    def __init__(self, item: discord.ui.Select, token: str) -> None:
        super().__init__(item)
        self.token = token

    @classmethod
    async def create(
        cls,
        token: str,
        spec: ListSpec,
        files_map: Optional[dict[str, bytes]] = None,
        client: Optional[discord.Client] = None,
    ) -> "RichSelect":
        files_map = files_map or {}
        options: list[discord.SelectOption] = []
        for opt in spec.options[:25]:
            emoji = None
            # Приоритет: emoji= (если указан) > file= (картинка -> эмодзи приложения)
            if opt.emoji:
                # Discord сам распарсит <:name:id> или <a:name:id>, а юникод оставит как есть
                emoji = discord.PartialEmoji.from_str(opt.emoji) if opt.emoji.startswith("<") else opt.emoji
            elif opt.image and opt.image in files_map:
                emoji = await emoji_for_image(client, opt.image, files_map[opt.image])

            options.append(
                discord.SelectOption(
                    label=(opt.label or f"Вариант {opt.index}")[:100],
                    value=str(opt.index),
                    description=(opt.description.replace("\n", " ")[:100] or None),
                    emoji=emoji,
                )
            )
        select: discord.ui.Select = discord.ui.Select(
            custom_id=f"mlrcs:{token}",
            placeholder=spec.placeholder[:150],
            options=options,
            min_values=1,
            max_values=1,
        )
        return cls(select, token)

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /) -> "RichSelect":
        return cls(item, match["token"])

    async def callback(self, interaction: discord.Interaction) -> None:
        values = self.item.values
        body, files = await load_payload(self.token)
        if body is None or not values:
            await interaction.response.send_message(
                "Содержимое больше недоступно.", ephemeral=True
            )
            return

        spec = parse_list_inner(body)
        chosen = next((o for o in spec.options if str(o.index) == values[0]), None)
        if chosen is None:
            await interaction.response.send_message("Вариант не найден.", ephemeral=True)
            return

        if chosen.kind == "url" and chosen.url:
            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    label=(chosen.label or DEFAULT_URL_LABEL)[:80],
                    url=chosen.url,
                    style=discord.ButtonStyle.link,
                )
            )
            await interaction.response.send_message(
                content=chosen.description or f"**{chosen.label}**",
                view=view,
                ephemeral=True,
            )
            return

        if chosen.kind == "ctxt" and chosen.body.strip():
            await _send_built(interaction, chosen.body, files)
            return

        await interaction.response.send_message(
            chosen.description or chosen.label, ephemeral=True
        )


# ---------------------------------------------------------------------------
# Сборка сообщения
# ---------------------------------------------------------------------------

@dataclass
class BuiltMessage:
    content: Optional[str] = None
    embed: Optional[discord.Embed] = None
    view: Optional[discord.ui.View] = None
    files: list[discord.File] = field(default_factory=list)
    used_files: set[str] = field(default_factory=set)

    @property
    def is_empty(self) -> bool:
        return not (self.content or self.embed or self.files or self.view)


async def build_message(
    raw: str,
    files_map: Optional[dict[str, bytes]] = None,
    *,
    user: Optional[discord.abc.User] = None,
    ping_mentions: bool = False,
    client: Optional[discord.Client] = None,
) -> BuiltMessage:
    """Превращает разметку ArkStorage в готовое сообщение Discord."""
    files_map = files_map or {}
    if user is not None:
        raw = raw.replace("[user]", user.mention)

    text, specs = parse_blocks(raw)
    text, color = extract_line_color(text)

    # Файлы, прикрепленные к сообщению (в т.ч. для эмбеда)
    built_files: list[discord.File] = []
    used: set[str] = set()

    # Имена файлов для эмбеда
    embed_image_name: Optional[str] = None
    embed_thumb_name: Optional[str] = None

    def file_repl(match: re.Match) -> str:
        name = _ref_name(match)
        data = files_map.get(name)
        if data is not None and name not in used:
            used.add(name)
            built_files.append(discord.File(io.BytesIO(data), filename=name))
        return ""

    def icfile_repl(match: re.Match) -> str:
        nonlocal embed_image_name
        name = _ref_name(match)
        data = files_map.get(name)
        if data is not None and name not in used:
            used.add(name)
            built_files.append(discord.File(io.BytesIO(data), filename=name))
            embed_image_name = name
        return ""

    def thfile_repl(match: re.Match) -> str:
        nonlocal embed_thumb_name
        name = _ref_name(match)
        data = files_map.get(name)
        if data is not None and name not in used:
            used.add(name)
            built_files.append(discord.File(io.BytesIO(data), filename=name))
            embed_thumb_name = name
        return ""

    text = _cleanup(ICFILE_RE.sub(icfile_repl, text))
    text = _cleanup(THFILE_RE.sub(thfile_repl, text))
    text = _cleanup(FILE_REF_RE.sub(file_repl, text))

    view: Optional[discord.ui.View] = None
    if specs:
        view = discord.ui.View(timeout=None)
        for spec in specs:
            try:
                if isinstance(spec, ButtonSpec):
                    if spec.kind == "url" and spec.url:
                        view.add_item(
                            discord.ui.Button(
                                label=spec.label,
                                url=spec.url,
                                style=discord.ButtonStyle.link,
                                emoji=spec.emoji or None,
                            )
                        )
                    elif spec.kind == "ctxt":
                        token = await register_body(spec.body, files_map)
                        view.add_item(
                            RichButton.create(
                                token,
                                spec.label,
                                nearest_button_style(spec.color),
                                spec.emoji,
                            )
                        )
                else:
                    token = await register_body(spec.raw, files_map)
                    view.add_item(await RichSelect.create(token, spec, files_map, client))
            except (ValueError, TypeError):
                continue  # превышен лимит компонентов — пропускаем лишнее
        if not view.children:
            view = None

    built = BuiltMessage(view=view, files=built_files, used_files=used)

    # ИЗМЕНЕНИЕ: Создаем эмбед, если есть цвет ИЛИ картинки, даже если текста нет
    if color is not None or embed_image_name or embed_thumb_name:
        built.embed = discord.Embed(description=text[:4096], color=discord.Color(color) if color else discord.Color.default())

        # Вставляем картинки в эмбед, если они были указаны
        if embed_image_name:
            built.embed.set_image(url=f"attachment://{embed_image_name}")
        if embed_thumb_name:
            built.embed.set_thumbnail(url=f"attachment://{embed_thumb_name}")
    elif text:
        built.content = text[:2000]

    return built


async def _send_built(
    interaction: discord.Interaction, body: str, files_map: dict[str, bytes]
) -> None:
    built = await build_message(
        body, files_map, user=interaction.user, client=interaction.client
    )
    if built.is_empty:
        await interaction.response.send_message("Пустое содержимое.", ephemeral=True)
        return
    await interaction.response.send_message(
        content=built.content,
        embed=built.embed,
        view=built.view or discord.utils.MISSING,
        files=built.files,
        ephemeral=True,
    )


async def send_payload(interaction: discord.Interaction, token: str) -> None:
    body, files = await load_payload(token)
    if body is None:
        await interaction.response.send_message(
            "Содержимое больше недоступно.", ephemeral=True
        )
        return
    await _send_built(interaction, body, files)


# ---------------------------------------------------------------------------
# Вложения команды
# ---------------------------------------------------------------------------

async def collect_attachments(
    message: discord.Message, limit: int = 10
) -> tuple[dict[str, bytes], list[str]]:
    """Скачивает вложения команды: {имя: байты} и список имён по порядку."""
    files_map: dict[str, bytes] = {}
    names: list[str] = []
    for attachment in message.attachments[:limit]:
        names.append(attachment.filename)
        if attachment.size > MAX_FILE_BYTES:
            continue
        try:
            files_map[attachment.filename] = await attachment.read()
        except (discord.HTTPException, discord.NotFound):
            continue
    return files_map, names
