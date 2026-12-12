"""ArkStorage — публикации в форум-каналах."""
from __future__ import annotations

from typing import Optional

import discord
from discord.ext import commands

from richtext import build_message, collect_attachments, normalize_file_refs
from utils import admin_cog_check, parse_channel_id

FORUM_USAGE = (
    "**Использование:**\n"
    "`!forum create <id форум-канала> [id тега]`\n"
    "`{название публикации}`\n"
    "`{содержание — текст, file=имя, !line, [btn={Название}{ctxt} ...], [list=...]}`"
)


class ForumCog(commands.Cog, name="Forum"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="forum", invoke_without_command=True)
    async def forum(self, ctx: commands.Context) -> None:
        await ctx.reply(FORUM_USAGE, mention_author=False)

    @forum.command(name="tags")
    async def forum_tags(self, ctx: commands.Context, channel: Optional[str] = None) -> None:
        """Показывает доступные теги форум-канала."""
        channel_id = parse_channel_id(channel or "")
        forum_channel = ctx.guild.get_channel(channel_id) if channel_id and ctx.guild else None
        if not isinstance(forum_channel, discord.ForumChannel):
            await ctx.reply("`!forum tags <id форум-канала>`", mention_author=False)
            return
        if not forum_channel.available_tags:
            await ctx.reply("У этого форума нет тегов.", mention_author=False)
            return
        lines = [f"**Теги форума {forum_channel.mention}:**"]
        for tag in forum_channel.available_tags:
            emoji = f"{tag.emoji} " if tag.emoji else ""
            lines.append(f"• {emoji}**{tag.name}** — `{tag.id}`")
        await ctx.reply("\n".join(lines), mention_author=False)

    @forum.command(name="create")
    async def forum_create(
        self,
        ctx: commands.Context,
        channel: Optional[str] = None,
        tag: Optional[str] = None,
        *,
        content: str = "",
    ) -> None:
        if ctx.guild is None:
            return
        channel_id = parse_channel_id(channel or "") if channel else None
        if channel_id is None:
            await ctx.reply(FORUM_USAGE, mention_author=False)
            return

        forum_channel = ctx.guild.get_channel(channel_id)
        if not isinstance(forum_channel, discord.ForumChannel):
            await ctx.reply(
                f"Канал `{channel_id}` не является форум-каналом.", mention_author=False
            )
            return

        # Второй аргумент — ID тега; если он не число, считаем его частью текста
        applied_tags: list[discord.ForumTag] = []
        if tag is not None:
            tag_id = parse_channel_id(tag)
            tag_obj = (
                discord.utils.get(forum_channel.available_tags, id=tag_id) if tag_id else None
            )
            if tag_obj is not None:
                applied_tags.append(tag_obj)
            else:
                content = f"{tag}\n{content}" if content else tag

        title, _, body = content.partition("\n")
        title = title.strip()
        if not title:
            await ctx.reply(
                "Укажите название публикации на первой строке после команды.",
                mention_author=False,
            )
            return

        files_map, names = await collect_attachments(ctx.message)
        raw = normalize_file_refs(body, names)
        built = await build_message(raw, files_map, client=self.bot)
        files = built.files

        kwargs: dict = {"name": title[:100]}
        if built.content:
            kwargs["content"] = built.content
        if built.embed:
            kwargs["embed"] = built.embed
        if built.view:
            kwargs["view"] = built.view
        if files:
            kwargs["files"] = files
        if applied_tags:
            kwargs["applied_tags"] = applied_tags
        if not built.content and not built.embed and not files:
            kwargs["content"] = title[:100]

        try:
            result = await forum_channel.create_thread(
                reason=f"ArkStorage: !forum от {ctx.author}", **kwargs
            )
        except discord.Forbidden:
            await ctx.reply(
                f"Нет прав на создание публикаций в {forum_channel.mention}.",
                mention_author=False,
            )
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось создать публикацию: `{exc}`", mention_author=False)
            return

        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass

        await ctx.send(
            f"Публикация создана: {result.thread.mention}", delete_after=15
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ForumCog(bot))
