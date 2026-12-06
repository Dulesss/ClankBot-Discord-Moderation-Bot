# Tickets cog: a button that opens a private support channel, and closing with a transcript.
import asyncio
import io
import os
import sqlite3
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

# Shared database with the other cogs (data/ is not uploaded to GitHub).
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "clankbot.db"

# How long the "Closing..." message shows before the channel is deleted.
CLOSE_DELAY_SECONDS = 5


def env_id(name: str) -> int | None:
    """Read a Discord ID from .env, or None if it isn't set."""
    value = os.getenv(name)
    return int(value) if value else None


def format_duration(seconds: int) -> str:
    """Turn a number of seconds into text like '2d 3h' or '15m'."""
    minutes = max(seconds // 60, 1)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = [f"{days}d" if days else "", f"{hours}h" if hours else "", f"{minutes}m" if minutes else ""]
    return " ".join(part for part in parts if part)


# ---------------------------------------------------------------------------
# Buttons and the form
# ---------------------------------------------------------------------------
# The panel and Close buttons are "persistent": they have a fixed custom_id
# and no timeout, and the cog registers them with bot.add_view() at startup.
# That way they keep working after the bot restarts.


class TicketPanelView(discord.ui.View):
    """The 🎫 Open a ticket button in #support."""

    def __init__(self, cog: "Tickets"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Open a ticket", emoji="🎫", style=discord.ButtonStyle.primary, custom_id="clankbot:ticket_open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Only one open ticket per person.
        existing = self.cog.open_ticket_channel(interaction.guild, interaction.user.id)
        if existing:
            await interaction.response.send_message(
                f"You already have an open ticket: {existing.mention}", ephemeral=True
            )
            return
        # Show the reason form. The ticket is made when it's submitted.
        await interaction.response.send_modal(TicketReasonModal(self.cog))


class TicketReasonModal(discord.ui.Modal, title="Open a ticket"):
    """The popup form asking what the ticket is about."""

    reason = discord.ui.TextInput(
        label="What do you need help with?",
        style=discord.TextStyle.paragraph,  # A big multi-line box.
        placeholder="Describe your issue so the moderators know how to help.",
        max_length=500,
    )

    def __init__(self, cog: "Tickets"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        # Creating a channel can take a moment, so tell Discord we're working on it.
        await interaction.response.defer(ephemeral=True, thinking=True)
        message = await self.cog.create_ticket(interaction, self.reason.value)
        await interaction.followup.send(message, ephemeral=True)


class TicketControlsView(discord.ui.View):
    """The 🔒 Close button inside every ticket."""

    def __init__(self, cog: "Tickets"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="clankbot:ticket_close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket = self.cog.get_ticket(interaction.channel.id)
        if ticket is None:
            await interaction.response.send_message("This ticket is already closed.", ephemeral=True)
            return
        if not self.cog.can_close(interaction.user, ticket):
            await interaction.response.send_message(
                "Only the person who opened this ticket or a moderator can close it.", ephemeral=True
            )
            return
        # Ask first, so nobody closes a ticket by accident.
        await interaction.response.send_message(
            "Close this ticket? A transcript will be saved and the channel deleted.",
            view=ConfirmCloseView(self.cog),
            ephemeral=True,
        )


class ConfirmCloseView(discord.ui.View):
    """The Yes / Cancel buttons after pressing Close. Not persistent: they expire after 30 seconds."""

    def __init__(self, cog: "Tickets"):
        super().__init__(timeout=30)
        self.cog = cog

    @discord.ui.button(label="Yes, close it", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Closing the ticket...", view=None)
        self.stop()
        await self.cog.close_ticket(interaction.channel, interaction.user)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Okay, the ticket stays open.", view=None)
        self.stop()


# ---------------------------------------------------------------------------
# The cog
# ---------------------------------------------------------------------------


class Tickets(commands.Cog):
    # /ticket add and /ticket remove live in this group. Hidden from members
    # without Timeout Members, like the moderation commands.
    ticket = app_commands.Group(
        name="ticket",
        description="Manage the ticket you're in",
        guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.category_id = env_id("TICKET_CATEGORY_ID")
        self.panel_channel_id = env_id("TICKET_PANEL_CHANNEL_ID")
        self.mod_role_id = env_id("MOD_ROLE_ID")
        self.log_channel_id = env_id("MOD_LOG_CHANNEL_ID")

        DB_PATH.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB_PATH)
        # One row per ticket. closed_at is empty while it's open.
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS tickets (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id   INTEGER NOT NULL,
                channel_id INTEGER,
                opener_id  INTEGER NOT NULL,
                reason     TEXT    NOT NULL,
                opened_at  INTEGER NOT NULL,
                closed_at  INTEGER,
                closed_by  INTEGER
            )
            """
        )
        self.db.commit()

    async def cog_load(self):
        # Make the panel and Close buttons work again after a restart.
        self.bot.add_view(TicketPanelView(self))
        self.bot.add_view(TicketControlsView(self))

    async def cog_unload(self):
        self.db.close()

    # -----------------------------------------------------------------------
    # Database helpers
    # -----------------------------------------------------------------------

    def get_ticket(self, channel_id: int) -> dict | None:
        """The open ticket in this channel, or None."""
        row = self.db.execute(
            "SELECT id, opener_id, reason, opened_at FROM tickets WHERE channel_id = ? AND closed_at IS NULL",
            (channel_id,),
        ).fetchone()
        if row is None:
            return None
        return {"id": row[0], "opener_id": row[1], "reason": row[2], "opened_at": row[3]}

    def mark_closed(self, ticket_id: int, closed_by: int | None):
        self.db.execute(
            "UPDATE tickets SET closed_at = ?, closed_by = ? WHERE id = ?", (int(time.time()), closed_by, ticket_id)
        )
        self.db.commit()

    def open_ticket_channel(self, guild: discord.Guild, user_id: int) -> discord.TextChannel | None:
        """This member's open ticket channel, if they have one."""
        rows = self.db.execute(
            "SELECT id, channel_id FROM tickets WHERE guild_id = ? AND opener_id = ? AND closed_at IS NULL",
            (guild.id, user_id),
        ).fetchall()
        for ticket_id, channel_id in rows:
            channel = guild.get_channel(channel_id) if channel_id else None
            if channel:
                return channel
            # The channel is gone (e.g. deleted by hand while the bot was off).
            self.mark_closed(ticket_id, None)
        return None

    def is_mod(self, member: discord.Member) -> bool:
        has_role = any(role.id == self.mod_role_id for role in member.roles)
        return has_role or member.guild_permissions.moderate_members

    def can_close(self, member: discord.Member, ticket: dict) -> bool:
        return member.id == ticket["opener_id"] or self.is_mod(member)

    # -----------------------------------------------------------------------
    # Opening
    # -----------------------------------------------------------------------

    async def create_ticket(self, interaction: discord.Interaction, reason: str) -> str:
        """Make the private channel. Returns the message to show the member."""
        guild, member = interaction.guild, interaction.user

        # Check again, in case they opened two forms at once.
        existing = self.open_ticket_channel(guild, member.id)
        if existing:
            return f"You already have an open ticket: {existing.mention}"

        category = guild.get_channel(self.category_id) if self.category_id else None
        if not isinstance(category, discord.CategoryChannel):
            return "Tickets aren't set up yet (the ticket category is missing). Please tell a moderator."
        mod_role = guild.get_role(self.mod_role_id) if self.mod_role_id else None

        # Who can see the channel: nobody, except the member, the mods and the bot.
        can_talk = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True
        )
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: can_talk,
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, manage_channels=True
            ),
        }
        if mod_role:
            overwrites[mod_role] = can_talk

        # Save first so we get the ticket number for the channel name.
        cursor = self.db.execute(
            "INSERT INTO tickets (guild_id, opener_id, reason, opened_at) VALUES (?, ?, ?, ?)",
            (guild.id, member.id, reason, int(time.time())),
        )
        ticket_id = cursor.lastrowid
        self.db.commit()
        try:
            channel = await guild.create_text_channel(
                f"ticket-{ticket_id:04d}-{member.name}",
                category=category,
                overwrites=overwrites,
                topic=f"Ticket #{ticket_id:04d} opened by {member} ({member.id})",
                reason=f"Ticket opened by {member}",
            )
        except discord.HTTPException as error:
            # Don't keep a ticket that has no channel.
            self.db.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
            self.db.commit()
            print(f"Warning: couldn't create a ticket channel: {error}")
            return "Something went wrong creating your ticket. Please tell a moderator."

        self.db.execute("UPDATE tickets SET channel_id = ? WHERE id = ?", (channel.id, ticket_id))
        self.db.commit()

        embed = discord.Embed(
            title=f"🎫 Ticket #{ticket_id:04d}",
            description=f"Thanks {member.mention}! A moderator will be with you soon.",
            color=discord.Color.blurple(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.set_footer(text="Press Close when you're done.")
        await channel.send(
            content=f"{member.mention} {mod_role.mention if mod_role else ''}".strip(),
            embed=embed,
            view=TicketControlsView(self),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True),
        )
        return f"Your ticket is open: {channel.mention}"

    # -----------------------------------------------------------------------
    # Closing
    # -----------------------------------------------------------------------

    async def build_transcript(self, channel: discord.TextChannel, ticket: dict) -> discord.File:
        """Every message in the ticket as a .txt file."""
        opener = channel.guild.get_member(ticket["opener_id"])
        lines = [
            f"Ticket #{ticket['id']:04d} in {channel.guild.name}",
            f"Opened by: {opener or 'Unknown'} ({ticket['opener_id']})",
            f"Reason: {ticket['reason']}",
            "=" * 60,
        ]
        async for message in channel.history(limit=None, oldest_first=True):
            when = message.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
            text = message.content
            for embed in message.embeds:  # The bot's own messages are mostly embeds.
                text += f" [embed: {embed.title or ''} {embed.description or ''}]"
            for attachment in message.attachments:
                text += f" [file: {attachment.url}]"
            lines.append(f"[{when}] {message.author}: {text.strip()}")
        data = io.BytesIO("\n".join(lines).encode("utf-8"))
        return discord.File(data, filename=f"ticket-{ticket['id']:04d}.txt")

    async def close_ticket(self, channel: discord.TextChannel, closed_by: discord.Member):
        ticket = self.get_ticket(channel.id)
        if ticket is None:
            return  # Someone else closed it a moment ago.
        self.mark_closed(ticket["id"], closed_by.id)

        await channel.send(f"🔒 Ticket closed by {closed_by.mention}. Deleting this channel in {CLOSE_DELAY_SECONDS} seconds...")
        transcript = await self.build_transcript(channel, ticket)

        # Post the summary and transcript in #mod-logs.
        log_channel = channel.guild.get_channel(self.log_channel_id) if self.log_channel_id else None
        if log_channel:
            embed = discord.Embed(
                title=f"🎫 Ticket #{ticket['id']:04d} Closed", color=discord.Color.dark_grey(), timestamp=discord.utils.utcnow()
            )
            embed.add_field(name="Opened by", value=f"<@{ticket['opener_id']}>")
            embed.add_field(name="Closed by", value=closed_by.mention)
            embed.add_field(name="Open for", value=format_duration(int(time.time()) - ticket["opened_at"]))
            embed.add_field(name="Reason", value=ticket["reason"], inline=False)
            embed.set_footer(text=f"User ID: {ticket['opener_id']}")
            try:
                await log_channel.send(embed=embed, file=transcript)
            except discord.HTTPException as error:
                print(f"Warning: couldn't post the ticket transcript: {error}")
        else:
            print("Warning: MOD_LOG_CHANNEL_ID isn't set or can't be found, so the transcript wasn't saved.")

        await asyncio.sleep(CLOSE_DELAY_SECONDS)
        try:
            await channel.delete(reason=f"Ticket closed by {closed_by}")
        except discord.HTTPException as error:
            print(f"Warning: couldn't delete the ticket channel: {error}")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        # If someone deletes a ticket channel by hand, mark the ticket closed.
        ticket = self.get_ticket(channel.id)
        if ticket:
            self.mark_closed(ticket["id"], None)

    # -----------------------------------------------------------------------
    # Commands
    # -----------------------------------------------------------------------

    # /ticketpanel: posts the Open a ticket button. Admins only.
    @app_commands.command(name="ticketpanel", description="Post the 'Open a ticket' button in the support channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def ticketpanel(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.panel_channel_id) if self.panel_channel_id else interaction.channel
        if channel is None:
            await interaction.response.send_message("I can't find the support channel from .env.", ephemeral=True)
            return
        embed = discord.Embed(
            title="🎫 Need help?",
            description=(
                "Press the button below to open a private ticket with the moderators.\n"
                "Only you and the moderators will be able to see it."
            ),
            color=discord.Color.blurple(),
        )
        await channel.send(embed=embed, view=TicketPanelView(self))
        await interaction.response.send_message(f"Ticket panel posted in {channel.mention}.", ephemeral=True)

    async def ticket_from_interaction(self, interaction: discord.Interaction) -> dict | None:
        ticket = self.get_ticket(interaction.channel.id)
        if ticket is None:
            await interaction.response.send_message("Use this inside a ticket channel.", ephemeral=True)
        return ticket

    # /ticket add: let another member into this ticket.
    @ticket.command(name="add", description="Add a member to this ticket")
    @app_commands.describe(member="Who to add")
    async def ticket_add(self, interaction: discord.Interaction, member: discord.Member):
        if await self.ticket_from_interaction(interaction) is None:
            return
        await interaction.channel.set_permissions(
            member, view_channel=True, send_messages=True, read_message_history=True, attach_files=True,
            reason=f"Added to ticket by {interaction.user}",
        )
        await interaction.response.send_message(f"➕ {member.mention} was added to this ticket.")

    # /ticket remove: take someone back out (not the person who opened it).
    @ticket.command(name="remove", description="Remove a member from this ticket")
    @app_commands.describe(member="Who to remove")
    async def ticket_remove(self, interaction: discord.Interaction, member: discord.Member):
        ticket = await self.ticket_from_interaction(interaction)
        if ticket is None:
            return
        if member.id == ticket["opener_id"]:
            await interaction.response.send_message(
                "You can't remove the person who opened the ticket. Close it instead.", ephemeral=True
            )
            return
        await interaction.channel.set_permissions(member, overwrite=None, reason=f"Removed from ticket by {interaction.user}")
        await interaction.response.send_message(f"➖ {member.mention} was removed from this ticket.")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            text = "You don't have permission to use this command."
        else:
            text = "Something went wrong. Check that I have the Manage Channels and Manage Permissions permissions."
            print(f"Error in a ticket command: {error!r}")
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


# discord.py calls this when bot.py loads "cogs.tickets".
async def setup(bot: commands.Bot):
    await bot.add_cog(Tickets(bot))
