from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

import db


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
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.channel_id != self.bracket_channel_id:
            await interaction.response.send_message(
                f"⛔ Please use bracket controls in <#{self.bracket_channel_id}>.",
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

    @app_commands.command(name="help", description="Show all NFL Playoff Bracket commands.")
    async def help_command(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🏈 NFL Playoff Bracket — Commands",
            description=(
                f"All commands can only be used in <#{self.bracket_channel_id}>.\n"
                "Picks lock **1 hour before** the first kickoff of each round."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(
            name="`/bracket <round>`",
            value="Open dropdown menus to submit or edit your picks for **Wild Card**, **Divisional**, **Conference**, or **Super Bowl**.",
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
        embed.set_footer(text="Re-run /bracket anytime before lock to change your picks.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="bracket", description="Submit or edit your picks for a playoff round.")
    @app_commands.choices(round=[
        app_commands.Choice(name="Wild Card", value="WC"),
        app_commands.Choice(name="Divisional", value="DIV"),
        app_commands.Choice(name="Conference", value="CONF"),
        app_commands.Choice(name="Super Bowl", value="SB"),
    ])
    async def bracket(self, interaction: discord.Interaction, round: app_commands.Choice[str]):
        round_row, games = await db.get_round_games_and_picks(
            self.bot.db_pool, round.value, interaction.user.id
        )
        if not round_row or not games:
            await interaction.response.send_message(
                f"No games loaded for **{round.name}** yet.",
                ephemeral=True,
            )
            return

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        lock_at = round_row["lock_at_utc"]
        ts = int(lock_at.replace(tzinfo=timezone.utc).timestamp())

        if now >= lock_at:
            await interaction.response.send_message(
                f"🔒 **{round_row['name']}** locked <t:{ts}:R>. Picks can no longer be edited.",
                ephemeral=True,
            )
            return

        view = RoundPickView(self.bot.db_pool, self.bracket_channel_id, games)
        await interaction.response.send_message(
            f"🏈 **{round_row['name']} Picks** — Locks <t:{ts}:R> (<t:{ts}:F>)\n"
            "Select a winner for each matchup below. Re-run `/bracket` anytime before lock to edit.",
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

        embed = discord.Embed(title=f"🏈 {target.display_name}'s Playoff Bracket", color=discord.Color.blue())
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        by_round: dict[str, list[dict]] = {}
        for r in rows:
            by_round.setdefault(r["round_name"], []).append(r)

        for rname, games in by_round.items():
            locked = now >= games[0]["lock_at_utc"]
            status_tag = "🔒 Locked" if locked else "🔓 Open"
            lines = []
            for g in games:
                pick = g["picked_team"] or "*(no pick)*"
                if g["status"] == "final" and g["winner_team"]:
                    icon = "✅" if g["picked_team"] == g["winner_team"] else "❌"
                else:
                    icon = "⏳"
                lines.append(f"{icon} `{g['away_team']} @ {g['home_team']}` — **{pick}**")
            embed.add_field(name=f"{rname} ({status_tag})", value="\n".join(lines), inline=False)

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