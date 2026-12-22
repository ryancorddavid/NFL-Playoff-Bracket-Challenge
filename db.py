import os
from datetime import datetime, timedelta, timezone
import aiomysql


async def create_db_pool() -> aiomysql.Pool:
    return await aiomysql.create_pool(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        db=os.getenv("MYSQL_DB", "ryandatabase"),
        minsize=1,
        maxsize=10,
        pool_recycle=300,
        autocommit=True,
    )


async def set_round_lock(
    pool: aiomysql.Pool,
    round_code: str,
    name: str,
    first_kickoff_utc: datetime,
    points_per_win: int = 1,
):
    lock_at = first_kickoff_utc - timedelta(hours=1)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO rounds (round_code, name, first_kickoff_utc, lock_at_utc, points_per_win)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    name = VALUES(name),
                    first_kickoff_utc = VALUES(first_kickoff_utc),
                    lock_at_utc = VALUES(lock_at_utc),
                    points_per_win = VALUES(points_per_win)
                """,
                (round_code, name, first_kickoff_utc, lock_at, points_per_win),
            )


async def get_round_games_and_picks(pool: aiomysql.Pool, round_code: str, user_id: int):
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM rounds WHERE round_code = %s",
                (round_code,),
            )
            round_row = await cur.fetchone()
            if not round_row:
                return None, []

            await cur.execute(
                """
                SELECT g.game_id, g.home_team, g.away_team, g.kickoff_utc,
                       g.winner_team, g.status, p.picked_team
                FROM games g
                LEFT JOIN picks p ON p.game_id = g.game_id AND p.user_id = %s
                WHERE g.round_code = %s
                ORDER BY g.kickoff_utc ASC, g.game_id ASC
                """,
                (user_id, round_code),
            )
            games = await cur.fetchall()
            return round_row, games


async def upsert_pick(
    pool: aiomysql.Pool,
    user_id: int,
    username: str,
    game_id: str,
    picked_team: str,
) -> tuple[bool, str]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT g.home_team, g.away_team, r.lock_at_utc
                FROM games g
                JOIN rounds r ON r.round_code = g.round_code
                WHERE g.game_id = %s
                """,
                (game_id,),
            )
            row = await cur.fetchone()
            if not row:
                return False, "Game not found."

            home, away, lock_at = row
            if picked_team not in (home, away):
                return False, "Invalid team for this matchup."
            if now >= lock_at:
                ts = int(lock_at.replace(tzinfo=timezone.utc).timestamp())
                return False, f"Editing for this round locked <t:{ts}:R>."

            await cur.execute(
                """
                INSERT INTO picks (user_id, username, game_id, picked_team)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    username = VALUES(username),
                    picked_team = VALUES(picked_team)
                """,
                (user_id, username, game_id, picked_team),
            )
    return True, f"Saved **{picked_team}** for `{game_id}`."


async def get_user_bracket(pool: aiomysql.Pool, user_id: int):
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                """
                SELECT r.round_code, r.name AS round_name, r.lock_at_utc,
                       g.game_id, g.home_team, g.away_team, g.winner_team, g.status,
                       p.picked_team
                FROM rounds r
                JOIN games g ON g.round_code = r.round_code
                LEFT JOIN picks p ON p.game_id = g.game_id AND p.user_id = %s
                ORDER BY r.first_kickoff_utc ASC, g.kickoff_utc ASC
                """,
                (user_id,),
            )
            return await cur.fetchall()


async def get_leaderboard(pool: aiomysql.Pool, limit: int = 10):
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(
                """
                SELECT user_id, username, points, correct_picks
                FROM scores
                ORDER BY points DESC, correct_picks DESC, username ASC
                LIMIT %s
                """,
                (limit,),
            )
            return await cur.fetchall()


async def set_game_winner_and_recalc(pool: aiomysql.Pool, game_id: str, winner_team: str) -> tuple[bool, str]:
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT home_team, away_team FROM games WHERE game_id = %s",
                (game_id,),
            )
            row = await cur.fetchone()
            if not row:
                return False, "Game not found."
            if winner_team not in row:
                return False, f"Winner must be `{row[0]}` or `{row[1]}`."

            await cur.execute(
                "UPDATE games SET winner_team = %s, status = 'final' WHERE game_id = %s",
                (winner_team, game_id),
            )
            await cur.execute(
                """
                INSERT INTO scores (user_id, username, points, correct_picks)
                SELECT
                    p.user_id,
                    MAX(p.username) AS username,
                    COALESCE(SUM(CASE WHEN g.status = 'final' AND p.picked_team = g.winner_team THEN r.points_per_win ELSE 0 END), 0) AS points,
                    COALESCE(SUM(CASE WHEN g.status = 'final' AND p.picked_team = g.winner_team THEN 1 ELSE 0 END), 0) AS correct_picks
                FROM picks p
                JOIN games g ON g.game_id = p.game_id
                JOIN rounds r ON r.round_code = g.round_code
                GROUP BY p.user_id
                ON DUPLICATE KEY UPDATE
                    username = VALUES(username),
                    points = VALUES(points),
                    correct_picks = VALUES(correct_picks)
                """
            )
    return True, f"Updated `{game_id}` winner to **{winner_team}** and recalculated leaderboard."