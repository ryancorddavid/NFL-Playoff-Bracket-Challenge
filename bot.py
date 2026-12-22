import json
import os
import discord
from discord.ext import commands
from dotenv import load_dotenv

import db

load_dotenv()


class PlayoffBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.db_pool = None
        with open("config.json", "r", encoding="utf-8") as f:
            self.config = json.load(f)

    async def setup_hook(self):
        self.db_pool = await db.create_db_pool()
        await self.load_extension("cogs.bracket")
        await self.tree.sync()

    async def close(self):
        if self.db_pool:
            self.db_pool.close()
            await self.db_pool.wait_closed()
        await super().close()

    async def on_ready(self):
        lock_env = os.getenv("BRACKET_LOCK_TIME", "default (2027-01-09 16:30 ET)")
        print(f"Logged in as {self.user} (ID: {self.user.id}) | Bracket Lock: {lock_env}")


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN not found in .env")
    bot = PlayoffBot()
    bot.run(token)