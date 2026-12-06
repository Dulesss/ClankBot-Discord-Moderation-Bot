# Moderation cog: /warn, /warnings, /mute, /unmute, /kick and logging to the mod channel.
import os
import sqlite3
import time
import traceback
from datetime import timedelta
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

# The warnings database lives in the data/ folder (not uploaded to GitHub).
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "clankbot.db"

# Discord's longest allowed timeout is 28 days.
MAX_MUTE_MINUTES = 28 * 24 * 60


def format_minutes(minutes: int) -> str:
    """Turn 90 into '1 hour 30 minutes'."""
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    parts = []
    for amount, word in ((days, "day"), (hours, "hour"), (mins, "minute")):
        if amount:
            parts.append(f"{amount} {word}{'s' if amount != 1 else ''}")
    return " ".join(parts)


class Moderation(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # Which channel to post logs in (from .env).
        channel_id = os.getenv("MOD_LOG_CHANNEL_ID")
        self.log_channel_id = int(channel_id) if channel_id else None
        if not self.log_channel_id:
            print("Warning: MOD_LOG_CHANNEL_ID is not set in .env, so nothing will be logged.")

        # Open the database and make the warnings table if it doesn't exist yet.
        DB_PATH.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB_PATH)
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS warnings (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id     INTEGER NOT NULL,
                user_id      INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason       TEXT    NOT NULL,
                created_at   INTEGER NOT NULL
            )
            """
        )
        self.db.commit()

    async def cog_unload(self):
        self.db.close()

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def check_target(self, interaction: discord.Interaction, target: discord.Member) -> str | None:
        """Returns a reason the target can't be moderated, or None if it's fine."""
        moderator = interaction.user
        guild = interaction.guild

        if target.id == moderator.id:
            return "You can't use this on yourself."
        if target.id == guild.me.id:
            return "I can't moderate myself."
        if target.id == guild.owner_id:
            return "The server owner can't be moderated."
        # Mods can only act on people below their own highest role.
        # (The server owner is allowed to act on anyone.)
        if moderator.id != guild.owner_id and target.top_role >= moderator.top_role:
            return "You can only moderate members whose highest role is below yours."
        # The bot also needs its role to be above the target's.
        if target.top_role >= guild.me.top_role:
            return (
                f"My role isn't high enough to moderate {target.mention}. "
                "Move ClankBot above their roles in Server Settings → Roles."
            )
        return None

    async def try_dm(self, member: discord.Member, text: str) -> bool:
        """DM a member. Returns False if their DMs are closed."""
        try:
            await member.send(text)
            return True
        except discord.HTTPException:
            return False

    async def send_log(
        self,
        guild: discord.Guild,
        action: str,
        color: discord.Color,
        target: discord.Member,
        moderator: discord.abc.User,
        reason: str,
        extra: dict | None = None,
    ):
        """Post an entry in the mod-log channel."""
        if not self.log_channel_id:
            return
        channel = guild.get_channel(self.log_channel_id)
        if channel is None:
            print(f"Warning: can't find the mod-log channel ({self.log_channel_id}).")
            return

        embed = discord.Embed(title=action, color=color, timestamp=discord.utils.utcnow())
        embed.add_field(name="Member", value=f"{target.mention} ({target})")
        embed.add_field(name="Moderator", value=moderator.mention)
        embed.add_field(name="Reason", value=reason, inline=False)
        for name, value in (extra or {}).items():
            embed.add_field(name=name, value=value)
        embed.set_footer(text=f"User ID: {target.id}")

        try:
            await channel.send(embed=embed)
        except discord.HTTPException as error:
            print(f"Warning: couldn't post in the mod-log channel: {error}")

    # -----------------------------------------------------------------------
    # /warn and /warnings
    # -----------------------------------------------------------------------

    @app_commands.command(name="warn", description="Warn a member and save it to their history")
    @app_commands.describe(member="Who to warn", reason="Why they're being warned")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 500],
    ):
        problem = self.check_target(interaction, member)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        # Save the warning, then count how many this member has in total.
        self.db.execute(
            "INSERT INTO warnings (guild_id, user_id, moderator_id, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (interaction.guild.id, member.id, interaction.user.id, reason, int(time.time())),
        )
        self.db.commit()
        (total,) = self.db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id = ? AND user_id = ?",
            (interaction.guild.id, member.id),
        ).fetchone()

        await interaction.response.send_message(
            f"⚠️ Warned {member.mention}. They now have **{total}** warning(s).", ephemeral=True
        )
        dm_sent = await self.try_dm(
            member, f"⚠️ You were warned in **{interaction.guild.name}**.\n**Reason:** {reason}"
        )
        await self.send_log(
            interaction.guild, "⚠️ Member Warned", discord.Color.yellow(), member, interaction.user, reason,
            {"Total warnings": str(total), "DM sent": "Yes" if dm_sent else "No (DMs closed)"},
        )

    @app_commands.command(name="warnings", description="Show a member's warning history")
    @app_commands.describe(member="Whose warnings to show")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def warnings(self, interaction: discord.Interaction, member: discord.Member):
        rows = self.db.execute(
            "SELECT moderator_id, reason, created_at FROM warnings "
            "WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC",
            (interaction.guild.id, member.id),
        ).fetchall()

        embed = discord.Embed(title=f"Warnings for {member}", color=discord.Color.orange())
        embed.set_thumbnail(url=member.display_avatar.url)
        if not rows:
            embed.description = "No warnings. ✅"
        else:
            embed.description = f"**{len(rows)}** warning(s) in total."
            # Show the 10 newest. <t:...:d> is shown as a date in each viewer's time zone.
            for number, (moderator_id, reason, created_at) in enumerate(rows[:10], start=1):
                embed.add_field(
                    name=f"#{len(rows) - number + 1} · <t:{created_at}:d>",
                    value=f"{reason}\n*by <@{moderator_id}>*",
                    inline=False,
                )
            if len(rows) > 10:
                embed.set_footer(text=f"Showing the 10 newest of {len(rows)}.")

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # -----------------------------------------------------------------------
    # /mute and /unmute (Discord's built-in timeout)
    # -----------------------------------------------------------------------

    @app_commands.command(name="mute", description="Time out a member so they can't chat")
    @app_commands.describe(
        member="Who to mute",
        minutes="How long, in minutes (up to 40320 = 28 days)",
        reason="Why they're being muted",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        minutes: app_commands.Range[int, 1, MAX_MUTE_MINUTES],
        reason: app_commands.Range[str, 1, 500],
    ):
        problem = self.check_target(interaction, member)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        await member.timeout(timedelta(minutes=minutes), reason=f"{reason} (by {interaction.user})")
        length = format_minutes(minutes)
        ends = int(time.time()) + minutes * 60

        await interaction.response.send_message(f"🔇 Muted {member.mention} for **{length}**.", ephemeral=True)
        dm_sent = await self.try_dm(
            member,
            f"🔇 You were muted in **{interaction.guild.name}** for {length}.\n**Reason:** {reason}",
        )
        await self.send_log(
            interaction.guild, "🔇 Member Muted", discord.Color.orange(), member, interaction.user, reason,
            {"Duration": length, "Ends": f"<t:{ends}:R>", "DM sent": "Yes" if dm_sent else "No (DMs closed)"},
        )

    @app_commands.command(name="unmute", description="Remove a member's timeout early")
    @app_commands.describe(member="Who to unmute", reason="Why they're being unmuted")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def unmute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 500] = "No reason given",
    ):
        if not member.is_timed_out():
            await interaction.response.send_message(f"{member.mention} isn't muted.", ephemeral=True)
            return
        problem = self.check_target(interaction, member)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        await member.timeout(None, reason=f"{reason} (by {interaction.user})")
        await interaction.response.send_message(f"🔊 Unmuted {member.mention}.", ephemeral=True)
        await self.send_log(
            interaction.guild, "🔊 Member Unmuted", discord.Color.green(), member, interaction.user, reason
        )

    # -----------------------------------------------------------------------
    # /kick
    # -----------------------------------------------------------------------

    @app_commands.command(name="kick", description="Kick a member from the server")
    @app_commands.describe(member="Who to kick", reason="Why they're being kicked")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.has_permissions(kick_members=True)
    async def kick(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 500],
    ):
        problem = self.check_target(interaction, member)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        # DM first: once they're kicked, the bot can't message them anymore.
        dm_sent = await self.try_dm(
            member, f"👢 You were kicked from **{interaction.guild.name}**.\n**Reason:** {reason}"
        )
        await member.kick(reason=f"{reason} (by {interaction.user})")

        await interaction.response.send_message(f"👢 Kicked {member}.", ephemeral=True)
        await self.send_log(
            interaction.guild, "👢 Member Kicked", discord.Color.red(), member, interaction.user, reason,
            {"DM sent": "Yes" if dm_sent else "No (DMs closed)"},
        )

    # -----------------------------------------------------------------------
    # Errors from any command in this file
    # -----------------------------------------------------------------------

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            message = "You don't have permission to use this command."
        elif isinstance(error, app_commands.CommandInvokeError) and isinstance(error.original, discord.Forbidden):
            message = (
                "I don't have permission to do that. Check that ClankBot's role has the right "
                "permissions and is above this member's roles."
            )
        else:
            message = "Something went wrong. Check the console for details."
            traceback.print_exception(error)

        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


# discord.py calls this when bot.py loads "cogs.moderation".
async def setup(bot: commands.Bot):
    await bot.add_cog(Moderation(bot))
