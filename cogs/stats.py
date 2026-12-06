# Stats cog: member count, server and user info, message activity and a leaderboard.
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

# Shared database with the moderation cog (data/ is not uploaded to GitHub).
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "clankbot.db"

# Only normal chat messages and replies count. Bot messages, slash command
# results and system messages ("X pinned a message") are skipped.
COUNTED_MESSAGE_TYPES = (discord.MessageType.default, discord.MessageType.reply)

WEEK_SECONDS = 7 * 24 * 60 * 60
MONTH_SECONDS = 30 * 24 * 60 * 60

MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def day_string(moment: datetime | None = None) -> str:
    """A date like '2026-12-05' in this computer's time zone."""
    moment = moment.astimezone() if moment else datetime.now()
    return moment.strftime("%Y-%m-%d")


def days_ago(days: int) -> str:
    return day_string(datetime.now() - timedelta(days=days))


class Stats(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # Optional channel for join/leave posts (from .env).
        channel_id = os.getenv("JOIN_LEAVE_CHANNEL_ID")
        self.join_leave_channel_id = int(channel_id) if channel_id else None

        DB_PATH.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB_PATH)
        # How many messages each member sent on each day.
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS message_counts (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                day      TEXT    NOT NULL,
                count    INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id, day)
            )
            """
        )
        # Every join and leave.
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS member_events (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                event    TEXT    NOT NULL,
                at       INTEGER NOT NULL
            )
            """
        )
        self.db.commit()

    async def cog_unload(self):
        self.db.close()

    # -----------------------------------------------------------------------
    # Tracking (runs in the background)
    # -----------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot or message.type not in COUNTED_MESSAGE_TYPES:
            return
        # Add 1 to today's count, or start it at 1.
        self.db.execute(
            "INSERT INTO message_counts (guild_id, user_id, day, count) VALUES (?, ?, ?, 1) "
            "ON CONFLICT (guild_id, user_id, day) DO UPDATE SET count = count + 1",
            (message.guild.id, message.author.id, day_string(message.created_at)),
        )
        self.db.commit()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        self.record_event(member, "join")
        embed = discord.Embed(
            title="📥 Member Joined",
            description=f"{member.mention} ({member})",
            color=discord.Color.green(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Account created", value=f"<t:{int(member.created_at.timestamp())}:R>")
        embed.add_field(name="Member count", value=str(member.guild.member_count))
        await self.post_join_leave(member, embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        self.record_event(member, "leave")
        embed = discord.Embed(
            title="📤 Member Left",
            description=f"{member.mention} ({member})",
            color=discord.Color.red(),
            timestamp=discord.utils.utcnow(),
        )
        if member.joined_at:
            embed.add_field(name="Joined", value=f"<t:{int(member.joined_at.timestamp())}:R>")
        embed.add_field(name="Member count", value=str(member.guild.member_count))
        await self.post_join_leave(member, embed)

    def record_event(self, member: discord.Member, event: str):
        self.db.execute(
            "INSERT INTO member_events (guild_id, user_id, event, at) VALUES (?, ?, ?, ?)",
            (member.guild.id, member.id, event, int(time.time())),
        )
        self.db.commit()

    async def post_join_leave(self, member: discord.Member, embed: discord.Embed):
        if not self.join_leave_channel_id:
            return
        channel = member.guild.get_channel(self.join_leave_channel_id)
        if channel is None:
            return
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text=f"User ID: {member.id}")
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            print(f"Warning: couldn't post in the join/leave channel: {error}")

    # -----------------------------------------------------------------------
    # Database helpers
    # -----------------------------------------------------------------------

    def message_total(self, guild_id: int, since_day: str | None = None, user_id: int | None = None) -> int:
        """Messages since a day (or all-time), for one member or everyone."""
        query = "SELECT COALESCE(SUM(count), 0) FROM message_counts WHERE guild_id = ?"
        params = [guild_id]
        if since_day:
            query += " AND day >= ?"
            params.append(since_day)
        if user_id:
            query += " AND user_id = ?"
            params.append(user_id)
        return self.db.execute(query, params).fetchone()[0]

    def ranking(self, guild_id: int, since_day: str | None = None) -> list[tuple[int, int]]:
        """Every member's (user_id, messages), most messages first."""
        query = "SELECT user_id, SUM(count) AS total FROM message_counts WHERE guild_id = ?"
        params = [guild_id]
        if since_day:
            query += " AND day >= ?"
            params.append(since_day)
        query += " GROUP BY user_id ORDER BY total DESC, user_id"
        return self.db.execute(query, params).fetchall()

    def join_leave_counts(self, guild_id: int, seconds: int) -> tuple[int, int]:
        joins, leaves = self.db.execute(
            "SELECT COALESCE(SUM(event = 'join'), 0), COALESCE(SUM(event = 'leave'), 0) "
            "FROM member_events WHERE guild_id = ? AND at >= ?",
            (guild_id, int(time.time()) - seconds),
        ).fetchone()
        return joins, leaves

    def recent_warnings(self, guild_id: int, user_id: int) -> int | None:
        """Warnings in the last 30 days, or None if moderation hasn't made its table yet."""
        try:
            return self.db.execute(
                "SELECT COUNT(*) FROM warnings WHERE guild_id = ? AND user_id = ? AND created_at >= ?",
                (guild_id, user_id, int(time.time()) - MONTH_SECONDS),
            ).fetchone()[0]
        except sqlite3.OperationalError:
            return None

    # -----------------------------------------------------------------------
    # /membercount
    # -----------------------------------------------------------------------

    @app_commands.command(name="membercount", description="Show the total number of members in this server")
    @app_commands.guild_only()  # Only works in a server, not in DMs.
    async def membercount(self, interaction: discord.Interaction):
        guild = interaction.guild

        embed = discord.Embed(
            title=f"{guild.name} Members",
            description=f"This server has **{guild.member_count}** members.",
            color=discord.Color.blurple(),
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        for label, seconds in (("This week", WEEK_SECONDS), ("Last 30 days", MONTH_SECONDS)):
            joins, leaves = self.join_leave_counts(guild.id, seconds)
            embed.add_field(name=label, value=f"📥 +{joins} joined · 📤 −{leaves} left")

        first = self.db.execute("SELECT MIN(at) FROM member_events WHERE guild_id = ?", (guild.id,)).fetchone()[0]
        if first:
            embed.set_footer(text="Joins and leaves are counted since tracking started.")
        else:
            embed.set_footer(text="No joins or leaves recorded yet. They're counted from now on.")

        await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------------
    # /serverinfo
    # -----------------------------------------------------------------------

    @app_commands.command(name="serverinfo", description="Show details about this server")
    @app_commands.guild_only()
    async def serverinfo(self, interaction: discord.Interaction):
        guild = interaction.guild
        bots = sum(member.bot for member in guild.members)
        humans = guild.member_count - bots
        created = int(guild.created_at.timestamp())

        embed = discord.Embed(title=f"📊 {guild.name}", color=discord.Color.blurple())
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="Owner", value=f"<@{guild.owner_id}>")
        embed.add_field(name="Created", value=f"<t:{created}:D> (<t:{created}:R>)")
        embed.add_field(
            name="Members",
            value=f"{guild.member_count} ({humans} human{'s' if humans != 1 else ''} · {bots} bot{'s' if bots != 1 else ''})",
        )
        embed.add_field(
            name="Channels",
            value=f"{len(guild.text_channels)} text · {len(guild.voice_channels)} voice · {len(guild.categories)} categories",
        )
        embed.add_field(name="Roles", value=str(len(guild.roles) - 1))  # Not counting @everyone.
        embed.add_field(name="Emojis", value=str(len(guild.emojis)))
        embed.add_field(
            name="Boosts", value=f"Level {guild.premium_tier} ({guild.premium_subscription_count or 0} boosts)"
        )
        embed.add_field(name="Messages this week", value=str(self.message_total(guild.id, days_ago(6))))
        embed.set_footer(text=f"Server ID: {guild.id}")

        await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------------
    # /userinfo
    # -----------------------------------------------------------------------

    @app_commands.command(name="userinfo", description="Show info about a member (or yourself)")
    @app_commands.describe(member="Who to look up (leave empty for yourself)")
    @app_commands.guild_only()
    async def userinfo(self, interaction: discord.Interaction, member: discord.Member | None = None):
        member = member or interaction.user
        guild = interaction.guild

        embed = discord.Embed(title=f"👤 {member}", color=member.color if member.color.value else discord.Color.blurple())
        embed.set_thumbnail(url=member.display_avatar.url)
        if member.joined_at:
            embed.add_field(name="Joined server", value=f"<t:{int(member.joined_at.timestamp())}:R>")
        embed.add_field(name="Account created", value=f"<t:{int(member.created_at.timestamp())}:D>")

        # Roles from highest to lowest, without @everyone.
        roles = [role.mention for role in reversed(member.roles) if role != guild.default_role]
        shown = ", ".join(roles[:15]) + (f" and {len(roles) - 15} more" if len(roles) > 15 else "")
        embed.add_field(name=f"Roles ({len(roles)})", value=shown or "None", inline=False)

        week = self.message_total(guild.id, days_ago(6), member.id)
        total = self.message_total(guild.id, None, member.id)
        embed.add_field(name="Messages (7 days)", value=str(week))
        embed.add_field(name="Messages (all-time)", value=str(total))

        # Rank on the all-time leaderboard.
        ranking = self.ranking(guild.id)
        rank = next((place for place, (user_id, _) in enumerate(ranking, start=1) if user_id == member.id), None)
        embed.add_field(name="Leaderboard rank", value=f"#{rank} of {len(ranking)}" if rank else "Unranked")

        # Warnings are private: only moderators see them, and then only they see the reply.
        is_mod = interaction.user.guild_permissions.moderate_members
        if is_mod:
            warnings = self.recent_warnings(guild.id, member.id)
            if warnings is not None:
                embed.add_field(name="Warnings (30 days) · mods only", value=str(warnings))
        if member.bot:
            embed.set_footer(text="This is a bot.")

        await interaction.response.send_message(embed=embed, ephemeral=is_mod)

    # -----------------------------------------------------------------------
    # /activity
    # -----------------------------------------------------------------------

    @app_commands.command(name="activity", description="Show how active the server has been this week")
    @app_commands.guild_only()
    async def activity(self, interaction: discord.Interaction):
        guild = interaction.guild
        week_start = days_ago(6)  # Today plus the 6 days before it.

        week_total = self.message_total(guild.id, week_start)
        today_total = self.message_total(guild.id, day_string())

        embed = discord.Embed(title="💬 Activity · last 7 days", color=discord.Color.teal())
        embed.add_field(name="Messages", value=f"{week_total} (today: {today_total})")

        busiest = self.db.execute(
            "SELECT day, SUM(count) AS total FROM message_counts WHERE guild_id = ? AND day >= ? "
            "GROUP BY day ORDER BY total DESC, day DESC LIMIT 1",
            (guild.id, week_start),
        ).fetchone()
        if busiest:
            weekday = datetime.strptime(busiest[0], "%Y-%m-%d").strftime("%A")
            embed.add_field(name="Busiest day", value=f"{weekday} ({busiest[1]})")
        active = self.db.execute(
            "SELECT COUNT(DISTINCT user_id) FROM message_counts WHERE guild_id = ? AND day >= ?",
            (guild.id, week_start),
        ).fetchone()[0]
        embed.add_field(name="Active members", value=str(active))

        top = self.ranking(guild.id, week_start)[:5]
        if top:
            lines = [f"{MEDALS.get(place, f'{place}.')} <@{user_id}> · {count}" for place, (user_id, count) in enumerate(top, start=1)]
            embed.add_field(name="Top chatters", value="\n".join(lines), inline=False)
        else:
            embed.description = "No messages counted yet this week."
        embed.set_footer(text="Bot messages and commands aren't counted. See /leaderboard for all-time.")

        await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------------
    # /leaderboard
    # -----------------------------------------------------------------------

    @app_commands.command(name="leaderboard", description="Top 10 members by messages sent")
    @app_commands.describe(period="Which time period to rank (default: all-time)")
    @app_commands.choices(
        period=[
            app_commands.Choice(name="All-time", value="all"),
            app_commands.Choice(name="This week", value="week"),
            app_commands.Choice(name="Today", value="today"),
        ]
    )
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction, period: app_commands.Choice[str] | None = None):
        guild = interaction.guild
        period_value = period.value if period else "all"
        since = {"all": None, "week": days_ago(6), "today": day_string()}[period_value]
        title = {"all": "All-time", "week": "This week", "today": "Today"}[period_value]

        ranking = self.ranking(guild.id, since)
        embed = discord.Embed(title=f"🏆 Message Leaderboard · {title}", color=discord.Color.gold())

        if not ranking:
            embed.description = "No messages counted yet. Start chatting!"
        else:
            lines = [
                f"{MEDALS.get(place, f'**{place}.**')} <@{user_id}> · {count} message{'s' if count != 1 else ''}"
                for place, (user_id, count) in enumerate(ranking[:10], start=1)
            ]
            embed.description = "\n".join(lines)

            # If you're not in the top 10, show where you are.
            mine = next(
                ((place, count) for place, (user_id, count) in enumerate(ranking, start=1) if user_id == interaction.user.id),
                None,
            )
            if mine and mine[0] > 10:
                embed.add_field(name="Your rank", value=f"#{mine[0]} with {mine[1]} messages")
        embed.set_footer(text="Bot messages and commands aren't counted.")

        await interaction.response.send_message(embed=embed)


# discord.py calls this when bot.py loads "cogs.stats".
async def setup(bot: commands.Bot):
    await bot.add_cog(Stats(bot))
