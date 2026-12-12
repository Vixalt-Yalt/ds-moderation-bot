"""ArkStorage — наказания: ban / mute / kick / unban / unmute."""
from __future__ import annotations

import time
from typing import Optional

import discord
from discord.ext import commands, tasks

from db import get_db
from utils import (
    admin_cog_check,
    humanize_duration,
    resolve_target_user,
    split_duration_reason,
)

MUTE_ROLE_NAME = "ArkStorage Muted"

# Переопределения прав для "замученных": запрет писать и входить в войсы
MUTED_OVERWRITE_TEXT = dict(
    send_messages=False,
    send_messages_in_threads=False,
    create_public_threads=False,
    create_private_threads=False,
    add_reactions=False,
)
MUTED_OVERWRITE_VOICE = dict(
    connect=False,
    speak=False,
    stream=False,
    use_soundboard=False,
)


class PunishmentsCog(commands.Cog, name="Punishments"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expiration_checker.start()

    async def cog_unload(self) -> None:
        self.expiration_checker.cancel()

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    # ------------------------------------------------------------------ #
    # Muted-роль
    # ------------------------------------------------------------------ #

    async def get_muted_role(self, guild: discord.Guild) -> Optional[discord.Role]:
        db = get_db()
        role: Optional[discord.Role] = None
        async with db.execute(
            "SELECT role_id FROM mute_roles WHERE guild_id = ?", (guild.id,)
        ) as cur:
            row = await cur.fetchone()
        if row:
            role = guild.get_role(row["role_id"])

        if role is None:
            role = discord.utils.get(guild.roles, name=MUTE_ROLE_NAME)
        if role is None:
            try:
                role = await guild.create_role(
                    name=MUTE_ROLE_NAME,
                    permissions=discord.Permissions.none(),
                    reason="ArkStorage: роль для мьюта",
                )
            except (discord.Forbidden, discord.HTTPException):
                return None

        await db.execute(
            "INSERT INTO mute_roles (guild_id, role_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET role_id = excluded.role_id",
            (guild.id, role.id),
        )
        await self._apply_muted_overwrites(guild, role)
        return role

    async def _apply_muted_overwrites(self, guild: discord.Guild, role: discord.Role) -> None:
        for channel in guild.channels:
            await self._apply_muted_overwrite(channel, role)

    @staticmethod
    async def _apply_muted_overwrite(channel, role: discord.Role) -> None:
        kwargs = dict(MUTED_OVERWRITE_TEXT)
        if isinstance(
            channel, (discord.VoiceChannel, discord.StageChannel, discord.CategoryChannel)
        ):
            kwargs.update(MUTED_OVERWRITE_VOICE)
        try:
            await channel.set_permissions(
                role,
                overwrite=discord.PermissionOverwrite(**kwargs),
                reason="ArkStorage: настройка мьюта",
            )
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel) -> None:
        """Новые каналы автоматически получают запреты для Muted-роли."""
        guild = channel.guild
        db = get_db()
        async with db.execute(
            "SELECT role_id FROM mute_roles WHERE guild_id = ?", (guild.id,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return
        role = guild.get_role(row["role_id"])
        if role:
            await self._apply_muted_overwrite(channel, role)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Если участник с активным мьютом вернулся — мьют восстанавливается."""
        db = get_db()
        async with db.execute(
            "SELECT 1 FROM punishments WHERE guild_id = ? AND user_id = ? AND type = 'mute' AND active = 1 "
            "AND (expires_at IS NULL OR expires_at > ?)",
            (member.guild.id, member.id, int(time.time())),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return
        role = await self.get_muted_role(member.guild)
        if role:
            try:
                await member.add_roles(role, reason="ArkStorage: активный мьют (повторный вход)")
            except (discord.Forbidden, discord.HTTPException):
                pass

    # ------------------------------------------------------------------ #
    # Проверки иерархии
    # ------------------------------------------------------------------ #

    def _check_hierarchy(self, ctx: commands.Context, target) -> Optional[str]:
        if not isinstance(target, discord.Member):
            return None
        guild = ctx.guild
        if target.id == self.bot.user.id:
            return "Я не могу применить наказание к самому себе."
        if target.id == guild.owner_id:
            return "Нельзя наказать владельца сервера."
        if target.id == ctx.author.id:
            return "Нельзя наказать самого себя."
        me = guild.me
        if me and target.top_role >= me.top_role:
            return (
                f"Не могу наказать **{target}**: его роль выше или равна моей. "
                "Поднимите роль бота в настройках сервера."
            )
        if isinstance(ctx.author, discord.Member) and ctx.author.id != guild.owner_id:
            if target.top_role >= ctx.author.top_role:
                return f"Нельзя наказать **{target}**: его роль не ниже вашей."
        return None

    async def _record(
        self,
        guild_id: int,
        user_id: int,
        ptype: str,
        reason: Optional[str],
        moderator_id: int,
        seconds: Optional[int],
        active: bool = True,
    ) -> None:
        db = get_db()
        expires = int(time.time()) + seconds if seconds else None
        await db.execute(
            "INSERT INTO punishments (guild_id, user_id, type, reason, moderator_id, created_at, expires_at, active) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, ptype, reason, moderator_id, int(time.time()), expires, int(active)),
        )

    async def _dm_user(self, user, text: str) -> None:
        try:
            await user.send(text)
        except (discord.Forbidden, discord.HTTPException):
            pass

    @staticmethod
    def _duration_text(seconds: Optional[int]) -> str:
        return humanize_duration(seconds) if seconds else "навсегда"

    # ------------------------------------------------------------------ #
    # !ban / !unban
    # ------------------------------------------------------------------ #

    @commands.command(name="ban")
    async def ban(
        self, ctx: commands.Context, target: Optional[str] = None, *, rest: str = ""
    ) -> None:
        user = await resolve_target_user(ctx, target)
        if user is None:
            await ctx.reply(
                "**Использование:** `!ban @user / id / ответом на сообщение [срок] [причина]`\n"
                "Срок: `30s` `10m` `7d` `2w` `1mo` `1y` (без срока — навсегда).",
                mention_author=False,
            )
            return
        error = self._check_hierarchy(ctx, user)
        if error:
            await ctx.reply(error, mention_author=False)
            return

        seconds, reason = split_duration_reason(rest)
        reason = reason or "Не указана"
        audit_reason = f"{reason} | Модератор: {ctx.author}"

        if isinstance(user, discord.Member):
            await self._dm_user(
                user,
                f"Вы заблокированы на сервере **{ctx.guild.name}** "
                f"({self._duration_text(seconds)}). Причина: {reason}",
            )
        try:
            await ctx.guild.ban(user, reason=audit_reason, delete_message_seconds=0)
        except discord.Forbidden:
            await ctx.reply("Нет прав на бан (проверьте иерархию ролей).", mention_author=False)
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось забанить: `{exc}`", mention_author=False)
            return

        await self._record(ctx.guild.id, user.id, "ban", reason, ctx.author.id, seconds)
        await ctx.reply(
            f"**Бан** — {user.mention} (`{user.id}`)\n"
            f"Срок: **{self._duration_text(seconds)}**\nПричина: {reason}",
            mention_author=False,
        )

    @commands.command(name="unban")
    async def unban(
        self, ctx: commands.Context, target: Optional[str] = None, *, rest: str = ""
    ) -> None:
        user = await resolve_target_user(ctx, target)
        if user is None and target and target.startswith("<@"):
            pass  # resolve_target_user уже обработал
        if user is None:
            # Поиск по нику среди забаненных
            query = (target or rest).strip().lower()
            if not query:
                await ctx.reply(
                    "**Использование:** `!unban @user / id / ответом на сообщение`",
                    mention_author=False,
                )
                return
            try:
                bans = [entry async for entry in ctx.guild.bans(limit=None)]
            except discord.Forbidden:
                await ctx.reply("Нет прав на просмотр списка банов.", mention_author=False)
                return
            for entry in bans:
                if query in entry.user.name.lower() or entry.user.id == (
                    int(query) if query.isdigit() else -1
                ):
                    user = entry.user
                    break
        if user is None:
            await ctx.reply("Пользователь не найден в списке банов.", mention_author=False)
            return

        try:
            await ctx.guild.unban(user, reason=f"Разбан | Модератор: {ctx.author}")
        except discord.NotFound:
            await ctx.reply(f"**{user}** не забанен на этом сервере.", mention_author=False)
            return
        except discord.Forbidden:
            await ctx.reply("Нет прав на разбан.", mention_author=False)
            return

        db = get_db()
        await db.execute(
            "UPDATE punishments SET active = 0 WHERE guild_id = ? AND user_id = ? AND type = 'ban'",
            (ctx.guild.id, user.id),
        )
        await ctx.reply(f"**Разбан** — {user.mention} (`{user.id}`)", mention_author=False)

    # ------------------------------------------------------------------ #
    # !mute / !unmute
    # ------------------------------------------------------------------ #

    @commands.command(name="mute")
    async def mute(
        self, ctx: commands.Context, target: Optional[str] = None, *, rest: str = ""
    ) -> None:
        user = await resolve_target_user(ctx, target)
        if not isinstance(user, discord.Member):
            await ctx.reply(
                "**Использование:** `!mute @user / id / ответом на сообщение [срок] [причина]`\n"
                "Срок: `30s` `10m` `7d` `2w` `1mo` `1y` (без срока — навсегда). "
                "Участник должен быть на сервере.",
                mention_author=False,
            )
            return
        error = self._check_hierarchy(ctx, user)
        if error:
            await ctx.reply(error, mention_author=False)
            return

        seconds, reason = split_duration_reason(rest)
        reason = reason or "Не указана"

        role = await self.get_muted_role(ctx.guild)
        if role is None:
            await ctx.reply(
                "Не удалось создать Muted-роль (нужно право «Управление ролями»).",
                mention_author=False,
            )
            return
        try:
            await user.add_roles(role, reason=f"{reason} | Модератор: {ctx.author}")
        except discord.Forbidden:
            await ctx.reply("Нет прав на выдачу роли мьюта.", mention_author=False)
            return

        await self._record(ctx.guild.id, user.id, "mute", reason, ctx.author.id, seconds)
        await self._dm_user(
            user,
            f"Вам выдан мьют на сервере **{ctx.guild.name}** "
            f"({self._duration_text(seconds)}). Вы не можете писать в каналы "
            f"и заходить в голосовые каналы. Причина: {reason}",
        )
        await ctx.reply(
            f"**Мьют** — {user.mention} (`{user.id}`)\n"
            f"Срок: **{self._duration_text(seconds)}**\nПричина: {reason}",
            mention_author=False,
        )

    @commands.command(name="unmute")
    async def unmute(
        self, ctx: commands.Context, target: Optional[str] = None, *, rest: str = ""
    ) -> None:
        user = await resolve_target_user(ctx, target)
        if not isinstance(user, discord.Member):
            await ctx.reply(
                "**Использование:** `!unmute @user / id / ответом на сообщение` "
                "(участник должен быть на сервере).",
                mention_author=False,
            )
            return

        role = discord.utils.get(ctx.guild.roles, name=MUTE_ROLE_NAME)
        db = get_db()
        if role and role in user.roles:
            try:
                await user.remove_roles(role, reason=f"Снятие мьюта | Модератор: {ctx.author}")
            except discord.Forbidden:
                await ctx.reply("Нет прав на снятие роли мьюта.", mention_author=False)
                return
        await db.execute(
            "UPDATE punishments SET active = 0 WHERE guild_id = ? AND user_id = ? AND type = 'mute'",
            (ctx.guild.id, user.id),
        )
        await self._dm_user(user, f"С вас снят мьют на сервере **{ctx.guild.name}**.")
        await ctx.reply(f"**Снят мьют** — {user.mention} (`{user.id}`)", mention_author=False)

    # ------------------------------------------------------------------ #
    # !kick
    # ------------------------------------------------------------------ #

    @commands.command(name="kick")
    async def kick(
        self, ctx: commands.Context, target: Optional[str] = None, *, reason: str = ""
    ) -> None:
        user = await resolve_target_user(ctx, target)
        if not isinstance(user, discord.Member):
            await ctx.reply(
                "**Использование:** `!kick @user / id / ответом на сообщение [причина]`",
                mention_author=False,
            )
            return
        error = self._check_hierarchy(ctx, user)
        if error:
            await ctx.reply(error, mention_author=False)
            return

        reason = reason.strip() or "Не указана"
        await self._dm_user(
            user, f"Вы кикнуты с сервера **{ctx.guild.name}**. Причина: {reason}"
        )
        try:
            await user.kick(reason=f"{reason} | Модератор: {ctx.author}")
        except discord.Forbidden:
            await ctx.reply("Нет прав на кик (проверьте иерархию ролей).", mention_author=False)
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось кикнуть: `{exc}`", mention_author=False)
            return

        await self._record(ctx.guild.id, user.id, "kick", reason, ctx.author.id, None, active=False)
        await ctx.reply(
            f"**Кик** — {user.mention} (`{user.id}`)\nПричина: {reason}",
            mention_author=False,
        )

    # ------------------------------------------------------------------ #
    # Фоновая проверка истёкших сроков
    # ------------------------------------------------------------------ #

    @tasks.loop(seconds=30)
    async def expiration_checker(self) -> None:
        now = int(time.time())
        db = get_db()
        async with db.execute(
            "SELECT * FROM punishments WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        ) as cur:
            rows = await cur.fetchall()

        for row in rows:
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None:
                await db.execute(
                    "UPDATE punishments SET active = 0 WHERE id = ?", (row["id"],)
                )
                continue
            try:
                if row["type"] == "ban":
                    await guild.unban(
                        discord.Object(id=row["user_id"]),
                        reason="ArkStorage: срок бана истёк",
                    )
                elif row["type"] == "mute":
                    role = discord.utils.get(guild.roles, name=MUTE_ROLE_NAME)
                    member = guild.get_member(row["user_id"])
                    if member is None:
                        try:
                            member = await guild.fetch_member(row["user_id"])
                        except (discord.NotFound, discord.HTTPException):
                            member = None
                    if member is not None and role is not None and role in member.roles:
                        await member.remove_roles(role, reason="ArkStorage: срок мьюта истёк")
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
            finally:
                await db.execute(
                    "UPDATE punishments SET active = 0 WHERE id = ?", (row["id"],)
                )

    @expiration_checker.before_loop
    async def before_expiration_checker(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PunishmentsCog(bot))
