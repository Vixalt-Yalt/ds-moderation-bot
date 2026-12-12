"""ArkStorage — публикация и редактирование постов от имени бота."""
from __future__ import annotations

from typing import Optional

import discord
from discord.ext import commands

from richtext import build_message, collect_attachments, normalize_file_refs
from utils import admin_cog_check, find_message, resolve_text_channel

POST_USAGE = (
    "**Использование:**\n"
    "`!post <id канала / #канал / здесь>`\n"
    "`[текст поста — любые строки, эмодзи, шрифты, файлы, стикеры]`\n\n"
    "Дополнительно: `!line #HEX`, `[btn={Название}{url} ...]`, "
    "`[btn={Название}{ctxt}{#HEX} ...]`, `[list=...]`, `file=имя.png` — см. README."
)


class PostsCog(commands.Cog, name="Posts"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.command(name="post")
    async def post(
        self,
        ctx: commands.Context,
        channel: Optional[str] = None,
        *,
        content: str = "",
    ) -> None:
        target = await resolve_text_channel(ctx, channel) if channel else None
        if target is None:
            await ctx.reply(POST_USAGE, mention_author=False)
            return

        files_map, names = await collect_attachments(ctx.message)
        raw = normalize_file_refs(content, names)
        built = await build_message(raw, files_map, client=self.bot)

        # Прикрепляются только файлы, указанные через file=имя (остальные игнорируются)
        files = built.files
        stickers = list(ctx.message.stickers)

        if built.is_empty and not files and not stickers:
            await ctx.reply(
                "Пост пуст: добавьте текст, файлы, стикеры или кнопки.", mention_author=False
            )
            return

        kwargs: dict = {}
        if built.content:
            kwargs["content"] = built.content
        if built.embed:
            kwargs["embed"] = built.embed
        if built.view:
            kwargs["view"] = built.view
        if files:
            kwargs["files"] = files

        try:
            if stickers:
                try:
                    await target.send(stickers=stickers[:3], **kwargs)
                except (TypeError, discord.HTTPException):
                    await target.send(**kwargs)
            else:
                await target.send(**kwargs)
        except discord.Forbidden:
            await ctx.reply(
                f"Нет прав на отправку сообщений в {target.mention}.", mention_author=False
            )
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось опубликовать пост: `{exc}`", mention_author=False)
            return

        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass

    @commands.command(name="edit-post")
    async def edit_post(
        self,
        ctx: commands.Context,
        message_id: Optional[int] = None,
        *,
        content: str = "",
    ) -> None:
        if message_id is None:
            await ctx.reply(
                "**Использование:** `!edit-post <id поста>` + новое содержание "
                "(текст, `file=имя`, `!line`, `[btn={Название}{ctxt} ...]`, `[list=...]`).",
                mention_author=False,
            )
            return
        if ctx.guild is None:
            return

        message = await find_message(ctx.guild, message_id)
        if message is None:
            await ctx.reply(
                f"Сообщение `{message_id}` не найдено на этом сервере.", mention_author=False
            )
            return
        if message.author.id != self.bot.user.id:
            await ctx.reply(
                "Я могу редактировать только собственные сообщения.", mention_author=False
            )
            return

        files_map, names = await collect_attachments(ctx.message)
        raw = normalize_file_refs(content, names)
        built = await build_message(raw, files_map, client=self.bot)
        files = built.files

        if built.is_empty and not files:
            await ctx.reply(
                "Новое содержание пусто: добавьте текст, файлы или кнопки.", mention_author=False
            )
            return

        try:
            await message.edit(
                content=built.content,
                embed=built.embed,
                attachments=files,
                view=built.view,
            )
        except discord.Forbidden:
            await ctx.reply("Нет прав на редактирование этого сообщения.", mention_author=False)
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось отредактировать пост: `{exc}`", mention_author=False)
            return

        await ctx.reply(f"Пост обновлён: {message.jump_url}", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PostsCog(bot))
