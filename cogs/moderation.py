# Moderation cog: warnings (with automatic mutes), mutes, kicks, bans and logging to the mod channel.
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

# Only warnings from the last 30 days count toward automatic mutes.
# Older ones stay in /warnings history but no longer count.
WARNING_WINDOW_DAYS = 30

# Automatic mutes: number of recent warnings -> mute length in minutes.
# The 6th warning and every one after it use the last (longest) entry.
AUTO_MUTE_MINUTES = {
    3: 10,            # 10 minutes
    4: 60,            # 1 hour
    5: 24 * 60,       # 1 day
    6: 7 * 24 * 60,   # 7 days
}

# Options for how many of a banned member's recent messages to delete.
DELETE_MESSAGES_CHOICES = [
    app_commands.Choice(name="Don't delete any", value=0),
    app_commands.Choice(name="Last hour", value=60 * 60),
    app_commands.Choice(name="Last 24 hours", value=24 * 60 * 60),
    app_commands.Choice(name="Last 7 days", value=7 * 24 * 60 * 60),
]


def format_minutes(minutes: int) -> str:
    """Turn 90 into '1 hour 30 minutes'."""
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    parts = []
    for amount, word in ((days, "day"), (hours, "hour"), (mins, "minute")):
        if amount:
            parts.append(f"{amount} {word}{'s' if amount != 1 else ''}")
    return " ".join(parts)


def auto_mute_minutes(recent_warnings: int) -> int | None:
    """How long to auto-mute for this many recent warnings, or None for no mute."""
    if recent_warnings < min(AUTO_MUTE_MINUTES):
        return None
    return AUTO_MUTE_MINUTES[min(recent_warnings, max(AUTO_MUTE_MINUTES))]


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

    def check_target(self, interaction: discord.Interaction, target: discord.abc.User) -> str | None:
        """Returns a reason the target can't be moderated, or None if it's fine."""
        moderator = interaction.user
        guild = interaction.guild

        if target.id == moderator.id:
            return "You can't use this on yourself."
        if target.id == guild.me.id:
            return "I can't moderate myself."
        if target.id == guild.owner_id:
            return "The server owner can't be moderated."

        # Role checks only apply to people who are in the server.
        # (/ban can also target someone who already left.)
        if isinstance(target, discord.Member):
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

    def count_warnings(self, guild_id: int, user_id: int) -> tuple[int, int]:
        """Returns (total warnings, warnings in the last 30 days)."""
        cutoff = int(time.time()) - WARNING_WINDOW_DAYS * 24 * 60 * 60
        total, recent = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(created_at >= ?), 0) FROM warnings WHERE guild_id = ? AND user_id = ?",
            (cutoff, guild_id, user_id),
        ).fetchone()
        return total, recent

    async def try_dm(self, user: discord.abc.User, text: str) -> bool:
        """DM someone. Returns False if their DMs are closed."""
        try:
            await user.send(text)
            return True
        except discord.HTTPException:
            return False

    async def send_log(
        self,
        guild: discord.Guild,
        action: str,
        color: discord.Color,
        target: discord.abc.User,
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
    # /warn, /warnings and /delwarn
    # -----------------------------------------------------------------------

    @app_commands.command(name="warn", description="Warn a member. 3+ warnings in 30 days also mutes them.")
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

        # Save the warning, then count this member's warnings.
        cursor = self.db.execute(
            "INSERT INTO warnings (guild_id, user_id, moderator_id, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (interaction.guild.id, member.id, interaction.user.id, reason, int(time.time())),
        )
        self.db.commit()
        warning_id = cursor.lastrowid
        total, recent = self.count_warnings(interaction.guild.id, member.id)

        # Automatic mute, if they've reached a step on the ladder.
        mute_minutes = auto_mute_minutes(recent)
        mute_note = None
        if mute_minutes:
            length = format_minutes(mute_minutes)
            try:
                await member.timeout(
                    timedelta(minutes=mute_minutes),
                    reason=f"Auto-mute: {recent} warnings in {WARNING_WINDOW_DAYS} days (by {interaction.user})",
                )
                mute_note = f"Muted for **{length}**"
            except discord.HTTPException:
                # e.g. the member is an Administrator, who can't be timed out.
                mute_note = f"Should be muted for {length}, but the mute failed"

        reply = f"⚠️ Warned {member.mention} (warning ID {warning_id}). They have **{recent}** warning(s) in the last {WARNING_WINDOW_DAYS} days."
        if mute_note:
            reply += f"\n🔇 Auto-mute: {mute_note}."
        await interaction.response.send_message(reply, ephemeral=True)

        dm = f"⚠️ You were warned in **{interaction.guild.name}**.\n**Reason:** {reason}"
        if mute_note and "failed" not in mute_note:
            dm += f"\n🔇 Because you have {recent} recent warnings, you've been muted for {format_minutes(mute_minutes)}."
        dm_sent = await self.try_dm(member, dm)

        extra = {
            "Warning ID": str(warning_id),
            f"Last {WARNING_WINDOW_DAYS} days": str(recent),
            "All-time": str(total),
        }
        if mute_note:
            extra["Auto-mute"] = mute_note.replace("**", "")
        extra["DM sent"] = "Yes" if dm_sent else "No (DMs closed)"
        await self.send_log(
            interaction.guild, "⚠️ Member Warned", discord.Color.yellow(), member, interaction.user, reason, extra
        )

    @app_commands.command(name="warnings", description="Show a member's warning history")
    @app_commands.describe(member="Whose warnings to show")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def warnings(self, interaction: discord.Interaction, member: discord.Member):
        rows = self.db.execute(
            "SELECT id, moderator_id, reason, created_at FROM warnings "
            "WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC, id DESC",
            (interaction.guild.id, member.id),
        ).fetchall()
        total, recent = self.count_warnings(interaction.guild.id, member.id)
        cutoff = int(time.time()) - WARNING_WINDOW_DAYS * 24 * 60 * 60

        embed = discord.Embed(title=f"Warnings for {member}", color=discord.Color.orange())
        embed.set_thumbnail(url=member.display_avatar.url)
        if not rows:
            embed.description = "No warnings. ✅"
        else:
            embed.description = (
                f"**{recent}** in the last {WARNING_WINDOW_DAYS} days (these count toward auto-mutes) · "
                f"**{total}** all-time"
            )
            # Show the 10 newest. <t:...:d> is shown as a date in each viewer's time zone.
            for warning_id, moderator_id, reason, created_at in rows[:10]:
                expired = " · expired" if created_at < cutoff else ""
                embed.add_field(
                    name=f"ID {warning_id} · <t:{created_at}:d>{expired}",
                    value=f"{reason}\n*by <@{moderator_id}>*",
                    inline=False,
                )
            footer = "Remove a mistaken warning with /delwarn and its ID."
            if len(rows) > 10:
                footer = f"Showing the 10 newest of {len(rows)}. " + footer
            embed.set_footer(text=footer)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="delwarn", description="Remove a mistaken warning by its ID")
    @app_commands.describe(member="Whose warning to remove", warning_id="The warning's ID, from /warnings")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    async def delwarn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        warning_id: int,
        reason: app_commands.Range[str, 1, 500] = "No reason given",
    ):
        row = self.db.execute(
            "SELECT reason FROM warnings WHERE id = ? AND guild_id = ? AND user_id = ?",
            (warning_id, interaction.guild.id, member.id),
        ).fetchone()
        if row is None:
            await interaction.response.send_message(
                f"{member.mention} has no warning with ID {warning_id}. Check /warnings for the right ID.",
                ephemeral=True,
            )
            return

        self.db.execute("DELETE FROM warnings WHERE id = ?", (warning_id,))
        self.db.commit()
        total, recent = self.count_warnings(interaction.guild.id, member.id)

        reply = f"🗑️ Removed warning ID {warning_id} from {member.mention}. They now have **{recent}** recent warning(s)."
        if member.is_timed_out():
            reply += "\nThey're still muted. Use /unmute if the mute should be lifted too."
        await interaction.response.send_message(reply, ephemeral=True)
        await self.send_log(
            interaction.guild, "🗑️ Warning Removed", discord.Color.blue(), member, interaction.user, reason,
            {"Removed warning": f"ID {warning_id}: {row[0]}", f"Last {WARNING_WINDOW_DAYS} days": str(recent), "All-time": str(total)},
        )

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
    # /ban and /unban
    # -----------------------------------------------------------------------

    @app_commands.command(name="ban", description="Ban someone from the server")
    @app_commands.describe(
        user="Who to ban (they don't have to be in the server)",
        reason="Why they're being banned",
        delete_messages="Also delete their recent messages",
    )
    @app_commands.choices(delete_messages=DELETE_MESSAGES_CHOICES)
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    async def ban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: app_commands.Range[str, 1, 500],
        delete_messages: app_commands.Choice[int] | None = None,
    ):
        # If they're in the server, Discord gives us a Member (with roles) instead.
        problem = self.check_target(interaction, user)
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return

        delete_seconds = delete_messages.value if delete_messages else 0
        in_server = isinstance(user, discord.Member)

        # DM first (only possible if they're still in the server).
        dm_sent = False
        if in_server:
            dm_sent = await self.try_dm(
                user, f"🔨 You were banned from **{interaction.guild.name}**.\n**Reason:** {reason}"
            )
        await interaction.guild.ban(
            user, reason=f"{reason} (by {interaction.user})", delete_message_seconds=delete_seconds
        )

        await interaction.response.send_message(f"🔨 Banned {user}.", ephemeral=True)
        await self.send_log(
            interaction.guild, "🔨 Member Banned", discord.Color.dark_red(), user, interaction.user, reason,
            {
                "Messages deleted": delete_messages.name if delete_messages else "None",
                "DM sent": "Yes" if dm_sent else ("No (DMs closed)" if in_server else "No (not in server)"),
            },
        )

    @app_commands.command(name="unban", description="Unban someone by their user ID")
    @app_commands.describe(
        user_id="Their user ID (shown in the ban's #mod-logs entry)",
        reason="Why they're being unbanned",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    async def unban(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: app_commands.Range[str, 1, 500] = "No reason given",
    ):
        user_id = user_id.strip()
        if not user_id.isdigit():
            await interaction.response.send_message(
                "That isn't a user ID. It should be a long number, like 123456789012345678.", ephemeral=True
            )
            return

        try:
            ban_entry = await interaction.guild.fetch_ban(discord.Object(id=int(user_id)))
        except discord.NotFound:
            await interaction.response.send_message(f"User ID {user_id} isn't banned.", ephemeral=True)
            return

        user = ban_entry.user
        await interaction.guild.unban(user, reason=f"{reason} (by {interaction.user})")
        await interaction.response.send_message(f"✅ Unbanned {user}.", ephemeral=True)
        await self.send_log(
            interaction.guild, "✅ Member Unbanned", discord.Color.green(), user, interaction.user, reason,
            {"Original ban reason": ban_entry.reason or "None given"},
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
