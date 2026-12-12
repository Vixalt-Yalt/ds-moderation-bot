"""ArkStorage — модерационный Discord-бот. Точка входа."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

import config
import db as database
from richtext import RichButton, RichSelect

LOG_FORMAT = "[%(asctime)s] %(levelname)-8s %(name)s: %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
log = logging.getLogger("arkstorage")

COGS = [
    "cogs.whitelist",
    "cogs.posts",
    "cogs.welcome",
    "cogs.tickets",
    "cogs.eroles",
    "cogs.punishments",
    "cogs.autorole",
    "cogs.invites",
    "cogs.forum",
    "cogs.survey",
]


class MirageStudioBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True          # входы участников (welcome, re-mute)
        intents.message_content = True  # чтение команд
        intents.reactions = True        # роли по реакциям
        intents.bans = True             # список банов (unban по нику)
        super().__init__(
            command_prefix=config.BOT_PREFIX,
            intents=intents,
            help_command=None,
            case_insensitive=True,
            allowed_mentions=discord.AllowedMentions(
                everyone=True, users=True, roles=True, replied_user=False
            ),
        )

    async def setup_hook(self) -> None:
        await database.init()
        # Кнопки [btn=ctxt] и списки [list=...] переживают перезапуск бота
        self.add_dynamic_items(RichButton, RichSelect)
        for extension in COGS:
            await self.load_extension(extension)
        log.info("Модули загружены: %s", ", ".join(COGS))

    async def on_ready(self) -> None:
        log.info("ArkStorage в сети: %s (ID %s)", self.user, self.user.id)
        log.info("Серверов: %s", len(self.guilds))
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching, name="за порядком | ArkStorage"
            )
        )

    async def on_command_error(self, ctx: commands.Context, error) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.CheckFailure):
            await ctx.reply(
                "Нет доступа: ваш ID отсутствует в whitelist ArkStorage.",
                mention_author=False,
            )
            return
        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
            await ctx.reply(
                "Неверные аргументы команды. Проверьте формат в README.",
                mention_author=False,
            )
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.reply("Эта команда работает только на сервере.", mention_author=False)
            return
        original = getattr(error, "original", error)
        log.exception("Ошибка команды '%s': %s", ctx.command, original)
        await ctx.reply(f"Произошла ошибка: `{original}`", mention_author=False)

    async def close(self) -> None:
        await database.close()
        await super().close()


def main() -> None:
    if not config.DISCORD_TOKEN:
        raise SystemExit(
            "DISCORD_TOKEN не задан.\n"
            "1. Скопируйте .env.example в .env\n"
            "2. Впишите токен бота из https://discord.com/developers/applications\n"
            "3. Запустите снова: python main.py"
        )
    MirageStudioBot().run(config.DISCORD_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
