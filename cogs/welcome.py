"""ArkStorage — приветствия новых участников."""
from __future__ import annotations

import time
from typing import Optional

import discord
from discord.ext import commands

from db import get_db
from richtext import (
    build_message,
    collect_attachments,
    load_payload,
    normalize_file_refs,
    register_body,
)
from utils import admin_cog_check, parse_channel_id

WELCOME_USAGE = (
    "**Приветствия — команды:**\n"
    "`!welcome create <название> <id сервера> <id канала>` + текст приветствия\n"
    "`[user]` — настоящий пинг вошедшего, поддерживаются `!line #HEX`, "
    "`[btn={Название}{ctxt} ...]`, `[list=...]`, `file=имя.png`\n"
    "`!welcome remove <название>` — удалить приветствие\n"
    "`!welcome list` — список активных приветствий"
)


class WelcomeCog(commands.Cog, name="Welcome"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    # ------------------------------------------------------------------ #
    # Команды
    # ------------------------------------------------------------------ #

    @commands.group(name="welcome", invoke_without_command=True)
    async def welcome(self, ctx: commands.Context) -> None:
        await ctx.reply(WELCOME_USAGE, mention_author=False)

    @welcome.command(name="create")
    async def welcome_create(
        self,
        ctx: commands.Context,
        name: Optional[str] = None,
        guild_id: Optional[int] = None,
        channel: Optional[str] = None,
        *,
        content: str = "",
    ) -> None:
        if not name or guild_id is None or not channel or not content.strip():
            await ctx.reply(WELCOME_USAGE, mention_author=False)
            return

        channel_id = parse_channel_id(channel)
        if channel_id is None:
            await ctx.reply("Некорректный канал: укажите ID или #упоминание.", mention_author=False)
            return

        # Вложения команды кешируются, чтобы работать при входе участника позже
        files_map, names = await collect_attachments(ctx.message)
        raw = normalize_file_refs(content, names)
        # Кешируются только файлы, указанные через file=имя (остальные игнорируются)
        token = await register_body(raw, files_map)
        db = get_db()

        async with db.execute("SELECT name FROM welcomes WHERE name = ?", (name,)) as cur:
            exists = await cur.fetchone()

        if exists:
            await db.execute(
                "UPDATE welcomes SET guild_id = ?, channel_id = ?, content = ?, files_token = ?, "
                "created_by = ?, created_at = ? WHERE name = ?",
                (guild_id, channel_id, raw, token, ctx.author.id, int(time.time()), name),
            )
            await ctx.reply(f"Приветствие **{name}** обновлено.", mention_author=False)
            return

        await db.execute(
            "INSERT INTO welcomes (name, guild_id, channel_id, content, files_token, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, guild_id, channel_id, raw, token, ctx.author.id, int(time.time())),
        )
        await ctx.reply(
            f"Приветствие **{name}** создано.\n"
            f"Сервер: `{guild_id}` | Канал: <#{channel_id}> (`{channel_id}`)\n"
            "`[user]` будет заменён на настоящий пинг вошедшего участника.",
            mention_author=False,
        )

    @welcome.command(name="test")
    async def welcome_test(self, ctx: commands.Context, name: Optional[str] = None) -> None:
        """Предпросмотр приветствия в текущем канале."""
        if not name:
            await ctx.reply("`!welcome test <название>`", mention_author=False)
            return
        db = get_db()
        async with db.execute(
            "SELECT content, files_token FROM welcomes WHERE name = ?", (name,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            await ctx.reply(f"Приветствие **{name}** не найдено.", mention_author=False)
            return
        files: dict[str, bytes] = {}
        if row["files_token"]:
            _, files = await load_payload(row["files_token"])
        built = await build_message(
            row["content"], files, user=ctx.author, ping_mentions=True, client=self.bot
        )
        await ctx.send(
            content=built.content,
            embed=built.embed,
            view=built.view or discord.utils.MISSING,
            files=built.files,
        )

    @welcome.command(name="remove")
    async def welcome_remove(self, ctx: commands.Context, name: Optional[str] = None) -> None:
        if not name:
            await ctx.reply("`!welcome remove <название>`", mention_author=False)
            return
        db = get_db()
        cursor = await db.execute("DELETE FROM welcomes WHERE name = ?", (name,))
        if cursor.rowcount:
            await ctx.reply(f"Приветствие **{name}** удалено.", mention_author=False)
        else:
            await ctx.reply(f"Приветствие **{name}** не найдено.", mention_author=False)

    @welcome.command(name="list")
    async def welcome_list(self, ctx: commands.Context) -> None:
        db = get_db()
        async with db.execute(
            "SELECT name, guild_id, channel_id FROM welcomes ORDER BY created_at"
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            await ctx.reply("Активных приветствий нет.", mention_author=False)
            return
        lines = [f"**Активные приветствия ArkStorage — {len(rows)}:**"]
        for row in rows:
            guild = self.bot.get_guild(row["guild_id"])
            guild_name = f" ({guild.name})" if guild else ""
            lines.append(
                f"• **{row['name']}** — сервер `{row['guild_id']}`{guild_name}, "
                f"канал <#{row['channel_id']}> (`{row['channel_id']}`)"
            )
        await ctx.reply("\n".join(lines), mention_author=False)

    # ------------------------------------------------------------------ #
    # Событие входа участника
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        db = get_db()
        async with db.execute(
            "SELECT channel_id, content, files_token FROM welcomes WHERE guild_id = ?",
            (member.guild.id,),
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            return

        for row in rows:
            channel = member.guild.get_channel(row["channel_id"])
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(row["channel_id"])
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue
            if not isinstance(channel, discord.TextChannel):
                continue

            files: dict[str, bytes] = {}
            if row["files_token"]:
                _, files = await load_payload(row["files_token"])

            built = await build_message(
                row["content"], files, user=member, ping_mentions=True, client=self.bot
            )
            if built.is_empty:
                continue
            try:
                await channel.send(
                    content=built.content,
                    embed=built.embed,
                    view=built.view or discord.utils.MISSING,
                    files=built.files,
                    allowed_mentions=discord.AllowedMentions(
                        users=True, roles=True, everyone=True
                    ),
                )
            except (discord.Forbidden, discord.HTTPException):
                continue


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WelcomeCog(bot))
