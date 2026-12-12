"""ArkStorage — выдача ролей по реакциям (emoji roles)."""
from __future__ import annotations

import time
from typing import Optional

import discord
from discord.ext import commands

from db import get_db
from utils import (
    admin_cog_check,
    build_emoji,
    find_message,
    parse_emoji_role_pairs,
)

EROLES_USAGE = (
    "**Роли по реакциям — команды:**\n"
    "`!eroles create <id сообщения> <эмодзи> - <@роль> [<эмодзи> - <@роль> ...]`\n"
    "`!eroles remove <id сообщения>` — прекратить слежку и убрать реакции\n"
    "`!eroles list` — список отслеживаемых сообщений"
)


class ERolesCog(commands.Cog, name="ERoles"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    # ------------------------------------------------------------------ #
    # Команды
    # ------------------------------------------------------------------ #

    @commands.group(name="eroles", invoke_without_command=True)
    async def eroles(self, ctx: commands.Context) -> None:
        await ctx.reply(EROLES_USAGE, mention_author=False)

    @eroles.command(name="create")
    async def eroles_create(
        self,
        ctx: commands.Context,
        message_id: Optional[int] = None,
        *,
        pairs_text: str = "",
    ) -> None:
        if message_id is None or not pairs_text.strip():
            await ctx.reply(EROLES_USAGE, mention_author=False)
            return
        if ctx.guild is None:
            return

        message = await find_message(ctx.guild, message_id)
        if message is None:
            await ctx.reply(
                f"Сообщение `{message_id}` не найдено на этом сервере.", mention_author=False
            )
            return

        pairs = parse_emoji_role_pairs(pairs_text)
        if not pairs:
            await ctx.reply(
                "Не удалось распознать пары. Формат: `<эмодзи> - <@роль / id роли>`",
                mention_author=False,
            )
            return

        db = get_db()
        added: list[str] = []
        errors: list[str] = []

        for emoji_token, role_id in pairs:
            role = ctx.guild.get_role(role_id)
            if role is None:
                errors.append(f"`{emoji_token}` — роль `{role_id}` не найдена")
                continue
            emoji_obj = build_emoji(emoji_token)
            try:
                await message.add_reaction(emoji_obj)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, TypeError):
                errors.append(f"`{emoji_token}` — не удалось поставить реакцию")
                continue
            await db.execute(
                "INSERT INTO eroles (message_id, channel_id, guild_id, emoji, role_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(message_id, emoji) DO UPDATE SET role_id = excluded.role_id",
                (message.id, message.channel.id, ctx.guild.id, str(emoji_obj), role_id, int(time.time())),
            )
            added.append(f"{emoji_obj} → {role.mention}")

        response: list[str] = []
        if added:
            response.append(
                f"Слежка включена для сообщения `{message_id}`:\n" + "\n".join(added)
            )
        if errors:
            response.append("Не обработано:\n" + "\n".join(errors))
        await ctx.reply("\n\n".join(response), mention_author=False)

    @eroles.command(name="remove")
    async def eroles_remove(
        self, ctx: commands.Context, message_id: Optional[int] = None
    ) -> None:
        if message_id is None:
            await ctx.reply("`!eroles remove <id сообщения>`", mention_author=False)
            return
        if ctx.guild is None:
            return

        db = get_db()
        async with db.execute(
            "SELECT emoji FROM eroles WHERE message_id = ?", (message_id,)
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            await ctx.reply(
                f"За сообщением `{message_id}` не ведётся слежка.", mention_author=False
            )
            return

        message = await find_message(ctx.guild, message_id)
        removed_note = ""
        if message is not None:
            cleared = 0
            for row in rows:
                try:
                    await message.clear_reactions(build_emoji(row["emoji"]))
                    cleared += 1
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue
            removed_note = f", реакции удалены ({cleared})"
        else:
            removed_note = " (сообщение не найдено — убрана только слежка)"

        await db.execute("DELETE FROM eroles WHERE message_id = ?", (message_id,))
        await ctx.reply(
            f"Слежка за сообщением `{message_id}` прекращена{removed_note}.",
            mention_author=False,
        )

    @eroles.command(name="list")
    async def eroles_list(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        db = get_db()
        async with db.execute(
            "SELECT message_id, channel_id, emoji, role_id FROM eroles "
            "WHERE guild_id = ? ORDER BY message_id, created_at",
            (ctx.guild.id,),
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            await ctx.reply("Отслеживаемых сообщений нет.", mention_author=False)
            return

        grouped: dict[int, list] = {}
        for row in rows:
            grouped.setdefault(row["message_id"], []).append(row)

        lines = [f"**Роли по реакциям — {len(grouped)} сообщ.:**"]
        for message_id, items in grouped.items():
            channel_id = items[0]["channel_id"]
            lines.append(f"• Сообщение `{message_id}` (канал <#{channel_id}>):")
            for item in items:
                lines.append(f"   {item['emoji']} → <@&{item['role_id']}>")
        await ctx.reply("\n".join(lines), mention_author=False)

    # ------------------------------------------------------------------ #
    # Слежка за реакциями
    # ------------------------------------------------------------------ #

    async def _lookup_role(self, message_id: int, emoji_key: str) -> tuple[Optional[int], Optional[int]]:
        db = get_db()
        async with db.execute(
            "SELECT guild_id, role_id FROM eroles WHERE message_id = ? AND emoji = ?",
            (message_id, emoji_key),
        ) as cur:
            row = await cur.fetchone()
        return (row["guild_id"], row["role_id"]) if row else (None, None)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or payload.user_id == self.bot.user.id:
            return
        guild_id, role_id = await self._lookup_role(payload.message_id, str(payload.emoji))
        if role_id is None or guild_id != payload.guild_id:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        member = payload.member or guild.get_member(payload.user_id)
        if member is None or member.bot:
            return
        role = guild.get_role(role_id)
        if role is None:
            return
        try:
            await member.add_roles(role, reason="ArkStorage: роль по реакции")
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or payload.user_id == self.bot.user.id:
            return
        guild_id, role_id = await self._lookup_role(payload.message_id, str(payload.emoji))
        if role_id is None or guild_id != payload.guild_id:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        member = guild.get_member(payload.user_id)
        if member is None or member.bot:
            return
        role = guild.get_role(role_id)
        if role is None:
            return
        try:
            await member.remove_roles(role, reason="ArkStorage: роль по реакции снята")
        except (discord.Forbidden, discord.HTTPException):
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ERolesCog(bot))
