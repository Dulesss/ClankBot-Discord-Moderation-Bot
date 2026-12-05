# Minigames cog: coin toss, higher or lower, blackjack.
import random

import discord
from discord import app_commands
from discord.ext import commands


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
# The cog: the slash commands for all minigames
# ---------------------------------------------------------------------------

class Minigames(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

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


# discord.py calls this when bot.py loads "cogs.minigames".
async def setup(bot: commands.Bot):
    await bot.add_cog(Minigames(bot))
