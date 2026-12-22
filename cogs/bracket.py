import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

import db

# Single global lock deadline for the ENTIRE bracket.
# You can override this in your .env with BRACKET_LOCK_TIME=2027-01-09T16:30:00-05:00
_ENV_LOCK = os.getenv("BRACKET_LOCK_TIME")
if _ENV_LOCK:
    LOCK_TIME = datetime.fromisoformat(_ENV_LOCK).astimezone(timezone.utc)
else:
    # Default: Saturday, Jan 9, 2027 at 4:30 PM ET (converted to UTC)
    LOCK_TIME = datetime(2027, 1, 9, 16, 30, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


def is_bracket_locked() -> bool:
    """Returns True once the single submission deadline has passed."""
    return datetime.now(timezone.utc) >= LOCK_TIME


def lock_timestamp() -> int:
    """Unix timestamp for Discord's dynamic <t:UNIX:F> / <t:UNIX:R> formatting."""
    return int(LOCK_TIME.timestamp())


class GamePickSelect(discord.ui.Select):
    def __init__(self, pool, bracket_channel_id: int, game: dict):
        self.pool = pool
        self.bracket_channel_id = bracket_channel_id
        self.game_id = game["game_id"]
        current = game.get("picked_team")

        options = [
            discord.SelectOption(
                label=game["away_team"],
                value=game["away_team"],
                default=(current == game["away_team"]),
            ),
            discord.SelectOption(
                label=game["home_team"],
                value=game["home_team"],
                default=(current == game["home_team"]),
            ),
        ]
        super().__init__(
            placeholder=f"{game['away_team']} @ {game['home_team']}",
            min_values=1,
            max_values=1,
            options=options,
            custom_id=f"pick:{self.game_id}",
            disabled=is_bracket_locked(),
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.channel_id != self.bracket_channel_id:
            await interaction.response.send_message(
                f"⛔ Please use bracket controls in <#{self.bracket_channel_id}>.",
                ephemeral=True,
            )
            return

        # Hard stop even if the dropdown message was opened before the deadline
        if is_bracket_locked():
            await interaction.response.send_message(
                f"🔒 Brackets locked <t:{lock_timestamp()}:R> (<t:{lock_timestamp()}:F>). Picks can no longer be edited.",
                ephemeral=True,
            )
            return

        picked = self.values[0]
        ok, msg = await db.upsert_pick(
            self.pool,
            interaction.user.id,
            str(interaction.user),
            self.game_id,
            picked,
        )
        await interaction.response.send_message(
            ("✅ " if ok else "⛔ ") + msg,
            ephemeral=True,
        )


class RoundPickView(discord.ui.View):
    def __init__(self, pool, bracket_channel_id: int, games: list[dict]):
        super().__init__(timeout=300)
        for game in games[:5]:
            self.add_item(GamePickSelect(pool, bracket_channel_id, game))


class BracketCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.bracket_channel_id = bot.config["bracket"]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel_id != self.bracket_channel_id:
            await interaction.response.send_message(
                f"⛔ Please use bracket commands in <#{self.bracket_channel_id}>.",
                ephemeral=True,
            )
            return False
        return True

    @app_commands.command(name="help", description="Show rules, deadline, and all NFL Playoff Bracket commands.")
    async def help_command(self, interaction: discord.Interaction):
        ts = lock_timestamp()
        status = (
            f"🔒 **Locked** — Closed <t:{ts}:R> (<t:{ts}:F>). No further edits allowed."
            if is_bracket_locked()
            else f"🟢 **Open** — Edit anytime until <t:{ts}:F> (<t:{ts}:R>)."
        )

        embed = discord.Embed(
            title="🏈 NFL Playoff Bracket — Commands & Rules",
            description=(
                f"All commands can only be used in <#{self.bracket_channel_id}>.\n"
                f"**Status:** {status}\n\n"
                "There is **one global deadline** for the entire bracket. "
                "Once that deadline passes, your picks are permanently locked — no round-by-round edits."
            ),
            color=discord.Color.red() if is_bracket_locked() else discord.Color.green(),
        )
        embed.add_field(
            name="`/bracket <round>`",
            value="Open dropdown menus to submit or edit your picks before the global deadline.",
            inline=False,
        )
        embed.add_field(
            name="`/my_bracket [user]`",
            value="View your submitted picks (or another member's) grouped by round with live status icons.",
            inline=False,
        )
        embed.add_field(
            name="`/leaderboard`",
            value="Show the top 10 standings sorted by total points and correct picks.",
            inline=False,
        )
        embed.add_field(
            name="`/set_winner <game_id> <winner_team>` *(Admin)*",
            value="Mark a game as final, record the winner, and recalculate the leaderboard.",
            inline=False,
        )
        embed.set_footer(text="Submit or edit your picks anytime before the global lock deadline.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="bracket", description="Submit or edit your playoff picks before the lock deadline.")
    @app_commands.choices(round=[
        app_commands.Choice(name="Wild Card", value="WC"),
        app_commands.Choice(name="Divisional", value="DIV"),
        app_commands.Choice(name="Conference", value="CONF"),
        app_commands.Choice(name="Super Bowl", value="SB"),
    ])
    async def bracket(self, interaction: discord.Interaction, round: app_commands.Choice[str]):
        if is_bracket_locked():
            ts = lock_timestamp()
            await interaction.response.send_message(
                f"🔒 Brackets locked <t:{ts}:R> (<t:{ts}:F>). Picks can no longer be edited.",
                ephemeral=True,
            )
            return

        round_row, games = await db.get_round_games_and_picks(
            self.bot.db_pool, round.value, interaction.user.id
        )
        if not round_row or not games:
            await interaction.response.send_message(
                f"No games loaded for **{round.name}** yet.",
                ephemeral=True,
            )
            return

        ts = lock_timestamp()
        view = RoundPickView(self.bot.db_pool, self.bracket_channel_id, games)
        await interaction.response.send_message(
            f"🏈 **{round_row['name']} Picks** — Global lock <t:{ts}:R> (<t:{ts}:F>)\n"
            "Select a winner for each matchup below. Re-run `/bracket` anytime before the deadline to edit.",
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="my_bracket", description="View your submitted playoff bracket.")
    async def my_bracket(self, interaction: discord.Interaction, user: discord.Member | None = None):
        target = user or interaction.user
        rows = await db.get_user_bracket(self.bot.db_pool, target.id)
        if not rows:
            await interaction.response.send_message("No playoff games are configured yet.", ephemeral=True)
            return

        ts = lock_timestamp()
        status_line = f"🔒 **Locked** (closed <t:{ts}:R>)" if is_bracket_locked() else f"🔓 **Open** (locks <t:{ts}:R>)"

        embed = discord.Embed(
            title=f"🏈 {target.display_name}'s Playoff Bracket",
            description=status_line,
            color=discord.Color.red() if is_bracket_locked() else discord.Color.blue(),
        )

        by_round: dict[str, list[dict]] = {}
        for r in rows:
            by_round.setdefault(r["round_name"], []).append(r)

        for rname, games in by_round.items():
            lines = []
            for g in games:
                pick = g["picked_team"] or "*(no pick)*"
                if g["status"] == "final" and g["winner_team"]:
                    icon = "✅" if g["picked_team"] == g["winner_team"] else "❌"
                else:
                    icon = "⏳"
                lines.append(f"{icon} `{g['away_team']} @ {g['home_team']}` — **{pick}**")
            embed.add_field(name=rname, value="\n".join(lines), inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="leaderboard", description="View the NFL Playoff Challenge leaderboard.")
    async def leaderboard(self, interaction: discord.Interaction):
        rows = await db.get_leaderboard(self.bot.db_pool, limit=10)
        if not rows:
            await interaction.response.send_message("No scores yet — check back after games finish!", ephemeral=True)
            return

        lines = [
            f"**{i}.** {row['username']} — **{row['points']} pts** ({row['correct_picks']} correct)"
            for i, row in enumerate(rows, start=1)
        ]
        embed = discord.Embed(
            title="🏆 NFL Playoff Challenge Leaderboard",
            description="\n".join(lines),
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="set_winner", description="[Admin] Set a game winner and recalculate scores.")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_winner(self, interaction: discord.Interaction, game_id: str, winner_team: str):
        ok, msg = await db.set_game_winner_and_recalc(self.bot.db_pool, game_id, winner_team)
        await interaction.response.send_message(("✅ " if ok else "⛔ ") + msg, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(BracketCog(bot))