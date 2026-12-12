"""ArkStorage — управление whitelist администраторов."""
from __future__ import annotations

from typing import Optional

import discord
from discord.ext import commands

from utils import (
    admin_cog_check,
    is_whitelisted,
    load_whitelist_ids,
    resolve_target_user,
    whitelist_add,
    whitelist_remove,
)

USAGE = (
    "**Whitelist — команды:**\n"
    "`!whitelist add @user / id / ответом на сообщение` — добавить администратора\n"
    "`!whitelist remove @user / id / ответом на сообщение` — убрать администратора\n"
    "`!whitelist list` — список администраторов"
)


class WhitelistCog(commands.Cog, name="Whitelist"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="whitelist", invoke_without_command=True)
    async def whitelist(self, ctx: commands.Context) -> None:
        await ctx.reply(USAGE, mention_author=False)

    @whitelist.command(name="add")
    async def whitelist_add_cmd(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        user = await resolve_target_user(ctx, target)
        if user is None:
            await ctx.reply(
                "Не удалось найти пользователя. Укажите @упоминание, ID "
                "или используйте команду ответом на сообщение.",
                mention_author=False,
            )
            return
        if whitelist_add(user.id):
            await ctx.reply(
                f"**{user}** (`{user.id}`) добавлен в whitelist ArkStorage.",
                mention_author=False,
            )
        else:
            await ctx.reply(
                f"**{user}** (`{user.id}`) уже есть в whitelist.",
                mention_author=False,
            )

    @whitelist.command(name="remove")
    async def whitelist_remove_cmd(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        user = await resolve_target_user(ctx, target)
        if user is None:
            await ctx.reply(
                "Не удалось найти пользователя. Укажите @упоминание, ID "
                "или используйте команду ответом на сообщение.",
                mention_author=False,
            )
            return
        if whitelist_remove(user.id):
            await ctx.reply(
                f"**{user}** (`{user.id}`) удалён из whitelist ArkStorage.",
                mention_author=False,
            )
        else:
            await ctx.reply(
                f"**{user}** (`{user.id}`) и так отсутствует в whitelist.",
                mention_author=False,
            )

    @whitelist.command(name="list")
    async def whitelist_list_cmd(self, ctx: commands.Context) -> None:
        ids = load_whitelist_ids()
        if not ids:
            await ctx.reply("Whitelist пуст.", mention_author=False)
            return
        lines = []
        for uid in ids:
            lines.append(f"• <@{uid}> (`{uid}`)")
        header = f"**Whitelist ArkStorage — {len(ids)} чел.**"
        await ctx.reply(header + "\n" + "\n".join(lines), mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WhitelistCog(bot))
