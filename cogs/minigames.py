# Minigames cog: coin flip and higher or lower.
import random
import sqlite3
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

# Shared database with the other cogs (data/ is not uploaded to GitHub).
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "clankbot.db"


# ---------------------------------------------------------------------------
# Coin flip
# ---------------------------------------------------------------------------

class CoinFlipView(discord.ui.View):
    """The Heads and Tails buttons under a /coinflip message."""

    def __init__(self, player: discord.abc.User):
        # timeout=30: the buttons stop working after 30 seconds with no click.
        super().__init__(timeout=30)
        self.player = player   # The person who ran /coinflip.
        self.message = None    # Filled in after the message is sent.

    # Runs before every button click. Returning False blocks the click.
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.player.id:
            await interaction.response.send_message(
                "This isn't your coin flip! Start your own with /coinflip.",
                ephemeral=True,  # Only the person who clicked sees this.
            )
            return False
        return True

    def disable_buttons(self):
        for button in self.children:
            button.disabled = True

    async def flip(self, interaction: discord.Interaction, choice: str):
        result = random.choice(["Heads", "Tails"])
        won = choice == result

        embed = discord.Embed(
            title="🪙 Coin Flip",
            description=f"You picked **{choice}**.\nThe coin landed on **{result}**!",
            color=discord.Color.green() if won else discord.Color.red(),
        )
        embed.add_field(name="Result", value="You win! 🎉" if won else "You lose!")

        # Grey out the buttons, then replace the message with the result.
        self.disable_buttons()
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()  # The game is over, so on_timeout won't run.

    @discord.ui.button(label="Heads", style=discord.ButtonStyle.primary)
    async def heads(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.flip(interaction, "Heads")

    @discord.ui.button(label="Tails", style=discord.ButtonStyle.secondary)
    async def tails(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.flip(interaction, "Tails")

    # Runs if nobody clicks within the timeout.
    async def on_timeout(self):
        self.disable_buttons()
        if self.message:
            embed = discord.Embed(
                title="🪙 Coin Flip",
                description="You didn't pick in time. Run /coinflip to try again.",
                color=discord.Color.light_grey(),
            )
            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                pass  # The message was deleted, so there's nothing to update.


# ---------------------------------------------------------------------------
# Higher or lower
# ---------------------------------------------------------------------------

# Ace is the lowest card (1) and King the highest (13).
RANK_NAMES = {1: "A", 11: "J", 12: "Q", 13: "K"}
SUITS = ["♠️", "♥️", "♦️", "♣️"]


def new_deck() -> list[tuple[int, str]]:
    """All 52 cards as (rank, suit), shuffled."""
    deck = [(rank, suit) for rank in range(1, 14) for suit in SUITS]
    random.shuffle(deck)
    return deck


def card_name(card: tuple[int, str]) -> str:
    rank, suit = card
    return f"{RANK_NAMES.get(rank, rank)}{suit}"


class HigherLowerView(discord.ui.View):
    """The Higher and Lower buttons under a /higherlower message."""

    def __init__(self, cog: "Minigames", player: discord.Member):
        # 60 seconds per guess. Every new card resets the timer.
        super().__init__(timeout=60)
        self.cog = cog
        self.player = player
        self.message = None
        self.deck = new_deck()
        self.card = self.deck.pop()  # The card showing right now.
        self.streak = 0
        self.best = cog.get_best(player.guild.id, player.id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.player.id:
            await interaction.response.send_message(
                "This isn't your game! Start your own with /higherlower.",
                ephemeral=True,
            )
            return False
        return True

    def game_embed(self, description: str, color: discord.Color) -> discord.Embed:
        embed = discord.Embed(title="🃏 Higher or Lower", description=description, color=color)
        embed.add_field(name="Streak", value=str(self.streak))
        embed.add_field(name="Best", value=str(max(self.best, self.streak)))
        embed.set_footer(text="Ace is low, King is high. A tie counts as a win.")
        return embed

    def start_embed(self) -> discord.Embed:
        return self.game_embed(
            f"The card is **{card_name(self.card)}**.\nWill the next card be **higher** or **lower**?",
            discord.Color.gold(),
        )

    async def guess(self, interaction: discord.Interaction, guess: str):
        # If all 52 cards are used up, start a fresh deck.
        if not self.deck:
            self.deck = new_deck()
        old, new = self.card, self.deck.pop()
        self.card = new

        # A tie (same rank) counts as a correct guess.
        correct = new[0] >= old[0] if guess == "higher" else new[0] <= old[0]
        reveal = f"**{card_name(old)}** → **{card_name(new)}**. You said **{guess}**."

        if correct:
            self.streak += 1
            embed = self.game_embed(
                f"{reveal} ✅\n\nThe card is **{card_name(new)}**. Higher or lower?",
                discord.Color.green(),
            )
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await self.end_game(interaction, f"{reveal} ❌")

    async def end_game(self, interaction: discord.Interaction | None, reason: str):
        """Save the result, grey out the buttons and show the final score."""
        new_best = self.cog.save_game(self.player.guild.id, self.player.id, self.streak)
        text = f"{reason}\n\nGame over! Your streak was **{self.streak}**."
        if new_best:
            text += "\n🎉 **New best streak!**"
        embed = self.game_embed(text, discord.Color.red())

        for button in self.children:
            button.disabled = True
        self.stop()

        if interaction:
            await interaction.response.edit_message(embed=embed, view=self)
        elif self.message:
            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                pass  # The message was deleted.

    @discord.ui.button(label="Higher", emoji="⬆️", style=discord.ButtonStyle.success)
    async def higher(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.guess(interaction, "higher")

    @discord.ui.button(label="Lower", emoji="⬇️", style=discord.ButtonStyle.danger)
    async def lower(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.guess(interaction, "lower")

    async def on_timeout(self):
        await self.end_game(None, f"⏰ You didn't guess in time. The card was **{card_name(self.card)}**.")


# ---------------------------------------------------------------------------
# The cog: the slash commands for all minigames
# ---------------------------------------------------------------------------

class Minigames(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        DB_PATH.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB_PATH)
        # Each player's best streak and number of games, per server.
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS higherlower_scores (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                best     INTEGER NOT NULL,
                games    INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        self.db.commit()

    async def cog_unload(self):
        self.db.close()

    def get_best(self, guild_id: int, user_id: int) -> int:
        row = self.db.execute(
            "SELECT best FROM higherlower_scores WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        ).fetchone()
        return row[0] if row else 0

    def save_game(self, guild_id: int, user_id: int, streak: int) -> bool:
        """Record a finished game. Returns True if it beat the old best."""
        old_best = self.get_best(guild_id, user_id)
        self.db.execute(
            "INSERT INTO higherlower_scores (guild_id, user_id, best, games) VALUES (?, ?, ?, 1) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET best = MAX(best, excluded.best), games = games + 1",
            (guild_id, user_id, streak),
        )
        self.db.commit()
        return streak > old_best

    # /coinflip: pick heads or tails with a button, then flip.
    @app_commands.command(name="coinflip", description="Pick heads or tails, then flip a coin")
    async def coinflip(self, interaction: discord.Interaction):
        view = CoinFlipView(interaction.user)

        embed = discord.Embed(
            title="🪙 Coin Flip",
            description="Pick **Heads** or **Tails**!",
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(embed=embed, view=view)

        # Keep a handle on the message so on_timeout can edit it later.
        view.message = await interaction.original_response()

    # /higherlower: guess if the next card is higher or lower, as many times in a row as you can.
    @app_commands.command(name="higherlower", description="Guess if the next card is higher or lower")
    @app_commands.guild_only()  # Best streaks are saved per server.
    async def higherlower(self, interaction: discord.Interaction):
        view = HigherLowerView(self, interaction.user)
        await interaction.response.send_message(embed=view.start_embed(), view=view)
        view.message = await interaction.original_response()

    # /higherlower-top: the best streaks in this server.
    @app_commands.command(name="higherlower-top", description="Show the best higher or lower streaks in this server")
    @app_commands.guild_only()
    async def higherlower_top(self, interaction: discord.Interaction):
        rows = self.db.execute(
            "SELECT user_id, best, games FROM higherlower_scores WHERE guild_id = ? "
            "ORDER BY best DESC, games ASC LIMIT 10",
            (interaction.guild.id,),
        ).fetchall()

        embed = discord.Embed(title="🃏 Higher or Lower · Best Streaks", color=discord.Color.gold())
        if not rows:
            embed.description = "Nobody has played yet. Start with /higherlower!"
        else:
            medals = {1: "🥇", 2: "🥈", 3: "🥉"}
            embed.description = "\n".join(
                f"{medals.get(place, f'**{place}.**')} <@{user_id}> · {best} in a row "
                f"({games} game{'s' if games != 1 else ''})"
                for place, (user_id, best, games) in enumerate(rows, start=1)
            )
        await interaction.response.send_message(embed=embed)


# discord.py calls this when bot.py loads "cogs.minigames".
async def setup(bot: commands.Bot):
    await bot.add_cog(Minigames(bot))
