"""ArkStorage — система тикетов (панели с кнопками, логи, закрытие)."""
from __future__ import annotations

import re
import time
from typing import Optional

import discord
from discord.ext import commands

from db import get_db
from utils import admin_cog_check, parse_channel_id, resolve_text_channel

PANEL_TEXT = (
    "**ArkStorage Support Team**\n"
    "Нужна помощь?\n"
    "Нажмите кнопку ниже, чтобы создать тикет"
)

TICKET_OPEN_TEXT = (
    "{mention}, опишите вашу проблему, и наши модераторы ответят вам как можно скорее.\n"
    "Если хотите закрыть тикет, нажмите кнопку закрыть"
)

TICKETS_USAGE = (
    "**Тикеты — команды:**\n"
    "`!tickets create <название> <id канала панели> <id категории активных> "
    "<id категории закрытых> [id канала логов]`\n"
    "`!tickets remove <название>` — убрать доску\n"
    "`!tickets list` — список активных досок\n"
    "`!del` — удалить канал, в котором прописана команда"
)


def _sanitize_channel_base(name: str) -> str:
    base = re.sub(r"\s+", "-", name.strip().lower())
    base = re.sub(r"[^\w\-]", "", base, flags=re.UNICODE)
    base = base.strip("-")
    return base[:40] or "ticket"


async def _log(board, guild: discord.Guild, text: str) -> None:
    log_id = board["log_channel_id"] if board else None
    if not log_id:
        return
    channel = guild.get_channel(log_id)
    if isinstance(channel, discord.TextChannel):
        try:
            await channel.send(text)
        except (discord.Forbidden, discord.HTTPException):
            pass


async def _get_board(guild_id: int, name: str):
    db = get_db()
    async with db.execute(
        "SELECT * FROM ticket_boards WHERE guild_id = ? AND name = ?",
        (guild_id, name),
    ) as cur:
        return await cur.fetchone()


async def _get_board_by_panel(message_id: int):
    db = get_db()
    async with db.execute(
        "SELECT * FROM ticket_boards WHERE panel_message_id = ?", (message_id,)
    ) as cur:
        return await cur.fetchone()


async def _get_ticket(channel_id: int):
    db = get_db()
    async with db.execute(
        "SELECT * FROM tickets WHERE channel_id = ?", (channel_id,)
    ) as cur:
        return await cur.fetchone()


# ---------------------------------------------------------------------------
# Кнопки (persistent views)
# ---------------------------------------------------------------------------

class TicketPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Создать тикет",
        style=discord.ButtonStyle.success,
        custom_id="miragestudio:ticket_create",
    )
    async def create_ticket(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        guild = interaction.guild
        if guild is None or interaction.message is None:
            return
        board = await _get_board_by_panel(interaction.message.id)
        if board is None:
            await interaction.response.send_message(
                "Эта доска тикетов больше не активна.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        db = get_db()

        await db.execute(
            "UPDATE ticket_boards SET counter = counter + 1 WHERE guild_id = ? AND name = ?",
            (guild.id, board["name"]),
        )
        async with db.execute(
            "SELECT counter FROM ticket_boards WHERE guild_id = ? AND name = ?",
            (guild.id, board["name"]),
        ) as cur:
            row = await cur.fetchone()
        number = row["counter"] if row else 1

        base = _sanitize_channel_base(board["name"])
        channel_name = f"{base}-{number}"[:95]

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
                manage_permissions=True,
            ),
        }

        active_category = guild.get_channel(board["active_category_id"])
        if not isinstance(active_category, discord.CategoryChannel):
            active_category = None

        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=active_category,
                overwrites=overwrites,
                topic=f"ticket|{board['name']}|{interaction.user.id}|{number}",
                reason=f"ArkStorage: тикет от {interaction.user}",
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "Не удалось создать канал тикета: недостаточно прав.", ephemeral=True
            )
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(f"Ошибка создания тикета: `{exc}`", ephemeral=True)
            return

        await db.execute(
            "INSERT INTO tickets (channel_id, guild_id, board_name, creator_id, number, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', ?)",
            (channel.id, guild.id, board["name"], interaction.user.id, number, int(time.time())),
        )

        await channel.send(
            TICKET_OPEN_TEXT.format(mention=interaction.user.mention),
            view=TicketCloseView(),
        )
        await _log(
            board,
            guild,
            f"**Тикет создан** — {interaction.user.mention} (`{interaction.user.id}`) "
            f"открыл {channel.mention} (`{channel_name}`)",
        )
        await interaction.followup.send(f"Тикет создан: {channel.mention}", ephemeral=True)


class TicketCloseView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Закрыть",
        style=discord.ButtonStyle.danger,
        custom_id="miragestudio:ticket_close",
    )
    async def close_ticket(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        guild = interaction.guild
        channel = interaction.channel
        if guild is None or not isinstance(channel, discord.TextChannel):
            return

        ticket = await _get_ticket(channel.id)
        if ticket is None or ticket["status"] != "open":
            await interaction.response.send_message(
                "Этот тикет уже закрыт.", ephemeral=True
            )
            return

        await interaction.response.defer()
        board = await _get_board(guild.id, ticket["board_name"])

        creator = guild.get_member(ticket["creator_id"])
        if creator is None:
            try:
                creator = await guild.fetch_member(ticket["creator_id"])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                creator = None

        new_name = channel.name
        if not new_name.startswith("closed-"):
            new_name = f"closed-{new_name}"[:95]

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
                manage_permissions=True,
            ),
        }

        closed_category = None
        if board is not None:
            candidate = guild.get_channel(board["closed_category_id"])
            if isinstance(candidate, discord.CategoryChannel):
                closed_category = candidate

        try:
            await channel.edit(
                name=new_name,
                category=closed_category,
                overwrites=overwrites,
                sync_permissions=False,
                reason=f"ArkStorage: тикет закрыт ({interaction.user})",
            )
        except (discord.Forbidden, discord.HTTPException):
            try:
                await channel.edit(name=new_name, reason="ArkStorage: тикет закрыт")
            except (discord.Forbidden, discord.HTTPException):
                pass

        # Убираем доступ создателя тикета
        if creator is not None:
            try:
                await channel.set_permissions(
                    creator, overwrite=None, reason="ArkStorage: тикет закрыт"
                )
            except (discord.Forbidden, discord.HTTPException):
                pass

        db = get_db()
        await db.execute(
            "UPDATE tickets SET status = 'closed', closed_at = ? WHERE channel_id = ?",
            (int(time.time()), channel.id),
        )

        await channel.send(
            f"Тикет закрыт — {interaction.user.mention}. "
            "Доступ создателя отключён, канал перенесён в архив."
        )
        await _log(
            board,
            guild,
            f"**Тикет закрыт** — {interaction.user.mention} (`{interaction.user.id}`) "
            f"закрыл `{new_name}` (создатель: <@{ticket['creator_id']}>)",
        )


# ---------------------------------------------------------------------------
# Ког
# ---------------------------------------------------------------------------

class TicketsCog(commands.Cog, name="Tickets"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        # Persistent-кнопки продолжают работать после перезапуска бота
        self.bot.add_view(TicketPanelView())
        self.bot.add_view(TicketCloseView())

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="tickets", invoke_without_command=True)
    async def tickets(self, ctx: commands.Context) -> None:
        await ctx.reply(TICKETS_USAGE, mention_author=False)

    @tickets.command(name="create")
    async def tickets_create(
        self,
        ctx: commands.Context,
        name: Optional[str] = None,
        panel_channel: Optional[str] = None,
        active_category: Optional[str] = None,
        closed_category: Optional[str] = None,
        log_channel: Optional[str] = None,
    ) -> None:
        if not all([name, panel_channel, active_category, closed_category]):
            await ctx.reply(
                "**Использование:** `!tickets create <название> <id канала панели> "
                "<id категории активных> <id категории закрытых> [id канала логов]`",
                mention_author=False,
            )
            return
        if ctx.guild is None:
            return

        channel = await resolve_text_channel(ctx, panel_channel, allow_here=False)
        if channel is None:
            await ctx.reply("Канал панели не найден (ID или #упоминание).", mention_author=False)
            return

        active_id = parse_channel_id(active_category or "")
        closed_id = parse_channel_id(closed_category or "")
        active_cat = ctx.guild.get_channel(active_id) if active_id else None
        closed_cat = ctx.guild.get_channel(closed_id) if closed_id else None
        if not isinstance(active_cat, discord.CategoryChannel):
            await ctx.reply("Категория активных тикетов не найдена (нужен ID категории).", mention_author=False)
            return
        if not isinstance(closed_cat, discord.CategoryChannel):
            await ctx.reply("Категория закрытых тикетов не найдена (нужен ID категории).", mention_author=False)
            return

        log_id = parse_channel_id(log_channel) if log_channel else None
        log_ch = ctx.guild.get_channel(log_id) if log_id else None
        if log_channel and not isinstance(log_ch, discord.TextChannel):
            await ctx.reply("Канал логов не найден (нужен ID текстового канала).", mention_author=False)
            return

        db = get_db()
        if await _get_board(ctx.guild.id, name):
            await ctx.reply(
                f"Доска **{name}** уже существует. Удалите её: `!tickets remove {name}`.",
                mention_author=False,
            )
            return

        try:
            panel_message = await channel.send(PANEL_TEXT, view=TicketPanelView())
        except discord.Forbidden:
            await ctx.reply(f"Нет прав на отправку сообщений в {channel.mention}.", mention_author=False)
            return

        await db.execute(
            "INSERT INTO ticket_boards (guild_id, name, panel_channel_id, panel_message_id, "
            "active_category_id, closed_category_id, log_channel_id, counter, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                ctx.guild.id,
                name,
                channel.id,
                panel_message.id,
                active_cat.id,
                closed_cat.id,
                log_ch.id if isinstance(log_ch, discord.TextChannel) else None,
                ctx.author.id,
                int(time.time()),
            ),
        )
        await ctx.reply(
            f"Доска **{name}** создана: панель в {channel.mention}, "
            f"активные тикеты — `{active_cat.name}`, закрытые — `{closed_cat.name}`"
            + (f", логи — {log_ch.mention}." if isinstance(log_ch, discord.TextChannel) else "."),
            mention_author=False,
        )

    @tickets.command(name="remove")
    async def tickets_remove(self, ctx: commands.Context, name: Optional[str] = None) -> None:
        if not name:
            await ctx.reply("`!tickets remove <название>`", mention_author=False)
            return
        if ctx.guild is None:
            return
        db = get_db()
        board = await _get_board(ctx.guild.id, name)
        if board is None:
            await ctx.reply(f"Доска **{name}** не найдена.", mention_author=False)
            return

        await db.execute(
            "DELETE FROM ticket_boards WHERE guild_id = ? AND name = ?",
            (ctx.guild.id, name),
        )

        # Пытаемся убрать сообщение-панель
        channel = ctx.guild.get_channel(board["panel_channel_id"])
        if isinstance(channel, discord.TextChannel):
            try:
                message = await channel.fetch_message(board["panel_message_id"])
                await message.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        await ctx.reply(
            f"Доска **{name}** удалена (панель убрана, существующие тикеты не тронуты).",
            mention_author=False,
        )

    @tickets.command(name="list")
    async def tickets_list(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            return
        db = get_db()
        async with db.execute(
            "SELECT * FROM ticket_boards WHERE guild_id = ? ORDER BY created_at",
            (ctx.guild.id,),
        ) as cur:
            boards = await cur.fetchall()
        if not boards:
            await ctx.reply("Активных досок тикетов нет.", mention_author=False)
            return

        lines = [f"**Доски тикетов — {len(boards)}:**"]
        for board in boards:
            async with db.execute(
                "SELECT COUNT(*) AS c FROM tickets WHERE guild_id = ? AND board_name = ? AND status = 'open'",
                (ctx.guild.id, board["name"]),
            ) as cur:
                open_count = (await cur.fetchone())["c"]

            active_cat = ctx.guild.get_channel(board["active_category_id"])
            closed_cat = ctx.guild.get_channel(board["closed_category_id"])
            line = (
                f"• **{board['name']}** — панель <#{board['panel_channel_id']}>, "
                f"активные: `{active_cat.name if active_cat else board['active_category_id']}`, "
                f"закрытые: `{closed_cat.name if closed_cat else board['closed_category_id']}`, "
                f"открыто тикетов: **{open_count}**"
            )
            if board["log_channel_id"]:
                line += f", логи <#{board['log_channel_id']}>"
            lines.append(line)
        await ctx.reply("\n".join(lines), mention_author=False)

    @commands.command(name="del")
    async def del_channel(self, ctx: commands.Context) -> None:
        if ctx.guild is None or not isinstance(ctx.channel, discord.TextChannel):
            return
        db = get_db()
        await db.execute(
            "UPDATE tickets SET status = 'deleted', closed_at = ? WHERE channel_id = ?",
            (int(time.time()), ctx.channel.id),
        )
        try:
            await ctx.channel.delete(reason=f"ArkStorage: !del от {ctx.author}")
        except discord.Forbidden:
            await ctx.reply("Нет прав на удаление этого канала.", mention_author=False)
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось удалить канал: `{exc}`", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketsCog(bot))
