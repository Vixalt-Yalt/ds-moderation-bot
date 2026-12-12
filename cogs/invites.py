"""ArkStorage — создание приглашений на сервер (!greeting)."""
from __future__ import annotations

import time
from typing import Optional

import discord
from discord.ext import commands

from db import get_db
from utils import admin_cog_check, humanize_duration, parse_duration_arg

GREETING_USAGE = (
    "**Приглашения — команды:**\n"
    "`!greeting create <id сервера> <срок / all> <лимит / all>`\n"
    "Срок: `30m`, `12h`, `1d`, `7d` (максимум 7 дней — ограничение Discord), "
    "`all` — бессрочно.\n"
    "Лимит: число 1–100 или `all` — без ограничений.\n"
    "`!greeting list` — созданные приглашения\n"
    "`!greeting remove <код / ссылка>` — отозвать приглашение"
)

MAX_AGE_LIMIT = 604800   # 7 дней — максимум Discord
MAX_USES_LIMIT = 100     # максимум Discord


def _pick_channel(guild: discord.Guild) -> Optional[discord.abc.GuildChannel]:
    """Канал, в который будет вести приглашение."""
    me = guild.me
    candidates: list[discord.abc.GuildChannel] = []
    if guild.rules_channel:
        candidates.append(guild.rules_channel)
    if guild.system_channel:
        candidates.append(guild.system_channel)
    candidates.extend(guild.text_channels)
    candidates.extend(guild.voice_channels)
    for channel in candidates:
        try:
            if channel.permissions_for(me).create_instant_invite:
                return channel
        except Exception:
            continue
    return None


class InvitesCog(commands.Cog, name="Invites"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="greeting", invoke_without_command=True)
    async def greeting(self, ctx: commands.Context) -> None:
        await ctx.reply(GREETING_USAGE, mention_author=False)

    @greeting.command(name="create")
    async def greeting_create(
        self,
        ctx: commands.Context,
        guild_id: Optional[int] = None,
        duration: Optional[str] = None,
        limit: Optional[str] = None,
    ) -> None:
        if guild_id is None or duration is None or limit is None:
            await ctx.reply(GREETING_USAGE, mention_author=False)
            return

        guild = self.bot.get_guild(guild_id)
        if guild is None:
            await ctx.reply(
                f"Сервер `{guild_id}` не найден — бот должен состоять на нём.",
                mention_author=False,
            )
            return

        seconds, ok = parse_duration_arg(duration)
        if not ok:
            await ctx.reply(
                "Некорректный срок. Примеры: `30m`, `12h`, `1d`, `7d`, `all`.",
                mention_author=False,
            )
            return
        max_age = 0 if seconds is None else min(seconds, MAX_AGE_LIMIT)
        clamped_age = seconds is not None and seconds > MAX_AGE_LIMIT

        limit_raw = limit.strip().lower()
        if limit_raw in {"all", "inf", "infinite", "0", "бесконечно"}:
            max_uses = 0
        elif limit_raw.isdigit() and 1 <= int(limit_raw) <= MAX_USES_LIMIT:
            max_uses = int(limit_raw)
        else:
            await ctx.reply(
                f"Некорректный лимит: число от 1 до {MAX_USES_LIMIT} или `all`.",
                mention_author=False,
            )
            return

        channel = _pick_channel(guild)
        if channel is None:
            await ctx.reply(
                f"На сервере **{guild.name}** нет канала, где я могу создать приглашение "
                "(нужно право «Создать приглашение»).",
                mention_author=False,
            )
            return

        try:
            invite = await channel.create_invite(
                max_age=max_age,
                max_uses=max_uses,
                unique=True,
                reason=f"ArkStorage: !greeting от {ctx.author}",
            )
        except discord.Forbidden:
            await ctx.reply("Нет прав на создание приглашения.", mention_author=False)
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось создать приглашение: `{exc}`", mention_author=False)
            return

        db = get_db()
        await db.execute(
            "INSERT INTO invites (code, guild_id, channel_id, url, max_age, max_uses, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(code) DO NOTHING",
            (
                invite.code,
                guild.id,
                channel.id,
                invite.url,
                max_age,
                max_uses,
                ctx.author.id,
                int(time.time()),
            ),
        )

        age_text = "бессрочно" if max_age == 0 else humanize_duration(max_age)
        uses_text = "без ограничений" if max_uses == 0 else f"{max_uses} чел."
        note = (
            "\n> Discord ограничивает срок приглашения 7 днями — применено максимальное значение."
            if clamped_age
            else ""
        )
        await ctx.reply(
            f"**Приглашение создано**\n"
            f"Сервер: **{guild.name}** (`{guild.id}`)\n"
            f"Канал: {channel.mention}\n"
            f"Срок: **{age_text}** | Лимит: **{uses_text}**\n"
            f"{invite.url}{note}",
            mention_author=False,
        )

    @greeting.command(name="list")
    async def greeting_list(self, ctx: commands.Context) -> None:
        db = get_db()
        async with db.execute(
            "SELECT * FROM invites ORDER BY created_at DESC LIMIT 25"
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            await ctx.reply("Созданных приглашений нет.", mention_author=False)
            return

        lines = [f"**Приглашения ArkStorage — {len(rows)}:**"]
        for row in rows:
            guild = self.bot.get_guild(row["guild_id"])
            age = "бессрочно" if row["max_age"] == 0 else humanize_duration(row["max_age"])
            uses = "∞" if row["max_uses"] == 0 else str(row["max_uses"])
            expired = ""
            if row["max_age"] and row["created_at"] + row["max_age"] < int(time.time()):
                expired = " — истекло"
            lines.append(
                f"• {row['url']} — **{guild.name if guild else row['guild_id']}**, "
                f"срок: {age}, лимит: {uses}{expired}"
            )
        await ctx.reply("\n".join(lines), mention_author=False)

    @greeting.command(name="remove")
    async def greeting_remove(self, ctx: commands.Context, code: Optional[str] = None) -> None:
        if not code:
            await ctx.reply("`!greeting remove <код / ссылка>`", mention_author=False)
            return
        code = code.strip().rstrip("/").split("/")[-1]
        db = get_db()
        try:
            invite = await self.bot.fetch_invite(code)
            await invite.delete(reason=f"ArkStorage: отозвано {ctx.author}")
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
        cursor = await db.execute("DELETE FROM invites WHERE code = ?", (code,))
        if cursor.rowcount:
            await ctx.reply(f"Приглашение `{code}` отозвано.", mention_author=False)
        else:
            await ctx.reply(
                f"Приглашение `{code}` не найдено в списке (попытка отзыва выполнена).",
                mention_author=False,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(InvitesCog(bot))
