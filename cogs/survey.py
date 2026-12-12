"""ArkStorage — голосования и опросы Discord (native polls)."""
from __future__ import annotations

import datetime
import re
from typing import Optional

import discord
from discord.ext import commands

from utils import CUSTOM_EMOJI_RE, admin_cog_check, find_message, resolve_text_channel

SURVEY_USAGE = (
    "**Использование:**\n"
    "`!survey <id канала / #канал / здесь>`\n"
    "`{вопрос}`\n"
    "`{вариант 1}`\n"
    "`{вариант 2}`\n"
    "`term=24h`   — срок: `1h`, `4h`, `8h`, `24h`, `3d`, `1w`, `2w`\n"
    "`several=true` — разрешить несколько вариантов ответа\n\n"
    "`!survey stop <id сообщения с опросом>` — завершить опрос досрочно"
)

TERM_RE = re.compile(r"^\s*(?:term|срок)\s*=\s*(\S+)\s*$", re.IGNORECASE)
SEVERAL_RE = re.compile(r"^\s*(?:several|мультивыбор)\s*=\s*(\S+)\s*$", re.IGNORECASE)
TERM_UNITS = {"h": 1, "d": 24, "w": 168}

MIN_HOURS = 1
MAX_HOURS = 768  # 32 дня — максимум Discord
MAX_ANSWERS = 10


def parse_term(value: str) -> Optional[int]:
    """'24h' -> 24 (часы). Поддерживаются h / d / w."""
    match = re.match(r"^(\d{1,4})\s*([hdw])$", value.strip(), re.IGNORECASE)
    if not match:
        return None
    hours = int(match.group(1)) * TERM_UNITS[match.group(2).lower()]
    if not (MIN_HOURS <= hours <= MAX_HOURS):
        return None
    return hours


def split_answer_emoji(text: str) -> tuple[str, Optional[str]]:
    """Отделяет ведущий эмодзи варианта ответа: '🔥 Вариант' -> ('Вариант', '🔥')."""
    parts = text.split(maxsplit=1)
    if len(parts) == 2:
        head, tail = parts
        if CUSTOM_EMOJI_RE.match(head):
            return tail.strip(), head
        if len(head) <= 4 and all(ord(ch) > 0x2000 for ch in head):
            return tail.strip(), head
    return text.strip(), None


class SurveyCog(commands.Cog, name="Survey"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await admin_cog_check(ctx)

    @commands.group(name="survey", aliases=["servey", "poll"], invoke_without_command=True)
    async def survey(
        self,
        ctx: commands.Context,
        channel: Optional[str] = None,
        *,
        content: str = "",
    ) -> None:
        target = await resolve_text_channel(ctx, channel) if channel else None
        if target is None or not content.strip():
            await ctx.reply(SURVEY_USAGE, mention_author=False)
            return

        hours = 24
        multiple = False
        lines: list[str] = []

        for line in content.splitlines():
            term_match = TERM_RE.match(line)
            if term_match:
                parsed = parse_term(term_match.group(1))
                if parsed is None:
                    await ctx.reply(
                        "Некорректный `term`. Допустимо: `1h`, `4h`, `8h`, `24h`, `3d`, `1w`, `2w`.",
                        mention_author=False,
                    )
                    return
                hours = parsed
                continue
            several_match = SEVERAL_RE.match(line)
            if several_match:
                multiple = several_match.group(1).strip().lower() in {
                    "true", "yes", "1", "да", "on",
                }
                continue
            if line.strip():
                lines.append(line.strip())

        if len(lines) < 2:
            await ctx.reply(
                "Нужен вопрос и минимум один вариант ответа.\n\n" + SURVEY_USAGE,
                mention_author=False,
            )
            return

        question = lines[0][:300]
        answers = lines[1 : MAX_ANSWERS + 1]

        poll = discord.Poll(
            question=question,
            duration=datetime.timedelta(hours=hours),
            multiple=multiple,
        )
        for answer in answers:
            text, emoji = split_answer_emoji(answer)
            try:
                poll.add_answer(text=text[:55], emoji=emoji)
            except (TypeError, ValueError, discord.HTTPException):
                poll.add_answer(text=text[:55])

        try:
            message = await target.send(poll=poll)
        except discord.Forbidden:
            await ctx.reply(
                f"Нет прав на отправку опроса в {target.mention}.", mention_author=False
            )
            return
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось создать опрос: `{exc}`", mention_author=False)
            return

        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass

        await ctx.send(
            f"Опрос создан: {message.jump_url}\n"
            f"Срок: **{hours} ч.** | Несколько ответов: **{'да' if multiple else 'нет'}** | "
            f"ID для завершения: `{message.id}`",
            delete_after=30,
        )

    @survey.command(name="stop")
    async def survey_stop(self, ctx: commands.Context, message_id: Optional[int] = None) -> None:
        if message_id is None:
            await ctx.reply("`!survey stop <id сообщения с опросом>`", mention_author=False)
            return
        if ctx.guild is None:
            return

        message = await find_message(ctx.guild, message_id)
        if message is None:
            await ctx.reply(
                f"Сообщение `{message_id}` не найдено на этом сервере.", mention_author=False
            )
            return
        if message.poll is None:
            await ctx.reply("В этом сообщении нет опроса.", mention_author=False)
            return
        if message.author.id != self.bot.user.id:
            await ctx.reply(
                "Я могу завершать только собственные опросы.", mention_author=False
            )
            return

        try:
            await message.end_poll()
        except discord.HTTPException as exc:
            await ctx.reply(f"Не удалось завершить опрос: `{exc}`", mention_author=False)
            return

        results = []
        for answer in message.poll.answers:
            results.append(f"• {answer.text}: **{answer.vote_count}**")
        await ctx.reply(
            f"Опрос завершён: {message.jump_url}\n" + "\n".join(results),
            mention_author=False,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SurveyCog(bot))
