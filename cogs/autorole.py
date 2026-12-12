"""ArkStorage — автоматическая выдача ролей при входе на сервер."""
from __future__ import annotations

import time
from typing import Optional

import discord
from discord.ext import commands

from db import get_db
from utils import admin_cog_check, parse_role_id

AUTOROLE_USAGE = (
    "**Автороли — команды:**\n"
    "`!autorole create <название> <id сервера> <@роль / id роли>` — выдавать роль входящим\n"
    "`!autorole remove <название>` — убрать автороль\n"
    "`!autorole list` — список активных авторолей"
)


class AutoRoleCog(commands.Cog, name="AutoRole"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="autorole", invoke_without_command=True)
    async def autorole(self, ctx: commands.Context) -> None:
        await ctx.reply(AUTOROLE_USAGE, mention_author=False)

    @autorole.command(name="create")
    async def autorole_create(
        self,
        ctx: commands.Context,
        name: Optional[str] = None,
        guild_id: Optional[int] = None,
        role: Optional[str] = None,
    ) -> None:
        if not name or guild_id is None or not role:
            await ctx.reply(AUTOROLE_USAGE, mention_author=False)
            return

        role_id = parse_role_id(role)
        if role_id is None:
            await ctx.reply(
                "Некорректная роль: укажите @пинг роли или её ID.", mention_author=False
            )
            return

        guild = self.bot.get_guild(guild_id)
        role_obj = guild.get_role(role_id) if guild else None
        if guild is not None and role_obj is None:
            await ctx.reply(
                f"Роль `{role_id}` не найдена на сервере `{guild_id}`.", mention_author=False
            )
            return
        if guild is not None and role_obj is not None and guild.me.top_role <= role_obj:
            await ctx.reply(
                f"Роль **{role_obj.name}** выше или равна моей — я не смогу её выдавать. "
                "Поднимите роль бота выше в настройках сервера.",
                mention_author=False,
            )
            return

        db = get_db()
        await db.execute(
            "INSERT INTO autoroles (name, guild_id, role_id, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET guild_id = excluded.guild_id, "
            "role_id = excluded.role_id, created_by = excluded.created_by",
            (name, guild_id, role_id, ctx.author.id, int(time.time())),
        )
        await ctx.reply(
            f"Автороль **{name}** создана: при входе на сервер `{guild_id}` "
            f"участник получит <@&{role_id}>.\n"
            "Если роль уже есть — ничего не произойдёт.",
            mention_author=False,
        )

    @autorole.command(name="remove")
    async def autorole_remove(self, ctx: commands.Context, name: Optional[str] = None) -> None:
        if not name:
            await ctx.reply("`!autorole remove <название>`", mention_author=False)
            return
        db = get_db()
        cursor = await db.execute("DELETE FROM autoroles WHERE name = ?", (name,))
        if cursor.rowcount:
            await ctx.reply(f"Автороль **{name}** удалена.", mention_author=False)
        else:
            await ctx.reply(f"Автороль **{name}** не найдена.", mention_author=False)

    @autorole.command(name="list")
    async def autorole_list(self, ctx: commands.Context) -> None:
        db = get_db()
        async with db.execute(
            "SELECT name, guild_id, role_id FROM autoroles ORDER BY created_at"
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            await ctx.reply("Активных авторолей нет.", mention_author=False)
            return
        lines = [f"**Автороли ArkStorage — {len(rows)}:**"]
        for row in rows:
            guild = self.bot.get_guild(row["guild_id"])
            role = guild.get_role(row["role_id"]) if guild else None
            guild_part = f" ({guild.name})" if guild else ""
            role_part = f"`{role.name}`" if role else f"<@&{row['role_id']}>"
            lines.append(
                f"• **{row['name']}** — сервер `{row['guild_id']}`{guild_part}, "
                f"роль {role_part} (`{row['role_id']}`)"
            )
        await ctx.reply("\n".join(lines), mention_author=False)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        db = get_db()
        async with db.execute(
            "SELECT name, role_id FROM autoroles WHERE guild_id = ?", (member.guild.id,)
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            return

        existing = {role.id for role in member.roles}
        to_add: list[discord.Role] = []
        for row in rows:
            if row["role_id"] in existing:
                continue  # роль уже есть — ничего не делаем
            role = member.guild.get_role(row["role_id"])
            if role is not None:
                to_add.append(role)
        if not to_add:
            return
        try:
            await member.add_roles(*to_add, reason="ArkStorage: автороль при входе")
        except (discord.Forbidden, discord.HTTPException):
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutoRoleCog(bot))
