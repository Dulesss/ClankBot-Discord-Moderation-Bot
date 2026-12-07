# ClankBot

A Discord bot for moderating a server, tracking server stats, playing minigames and handling support tickets. It's written in Python with [discord.py](https://discordpy.readthedocs.io/), and every command is a slash command.

## Features

### 📊 Stats
| Command | What it does |
|---|---|
| `/membercount` | Total members, plus joins and leaves this week and over the last 30 days |
| `/serverinfo` | Owner, creation date, humans vs bots, channels, roles, emojis, boosts |
| `/userinfo [member]` | Join date, account age, roles, message counts and leaderboard rank. Mods also see recent warnings. |
| `/activity` | Messages over the last 7 days, busiest day, active members, top 5 chatters |
| `/leaderboard [period]` | Top 10 members by messages (all-time, this week or today) |

Messages are counted in the background. Bot messages, slash commands and system messages don't count.

### 🛡️ Moderation
| Command | What it does |
|---|---|
| `/warn member reason` | Warns a member. 3 or more warnings in 30 days mute them automatically (10 min → 1 hour → 1 day → 7 days). |
| `/warnings member` | Shows a member's warning history |
| `/delwarn member warning_id` | Removes a mistaken warning |
| `/mute member minutes reason` / `/unmute member` | Times a member out, or removes the timeout |
| `/kick member reason` | Kicks a member (they get a DM first) |
| `/ban user reason [delete_messages]` / `/unban user_id` | Bans someone (even if they're not in the server), or unbans them |

Every action is logged in your mod-log channel. Members are DMed when they're warned, muted, kicked or banned.

### 🎮 Minigames
| Command | What it does |
|---|---|
| `/coinflip` | Pick heads or tails, then flip |
| `/higherlower` | Guess if the next card is higher or lower. Keep your streak going as long as you can. |
| `/higherlower-top` | The best higher or lower streaks in the server |

### 🎫 Tickets
| Command | What it does |
|---|---|
| `/ticketpanel` | Posts an **Open a ticket** button in your support channel (admins only) |
| `/ticket add member` / `/ticket remove member` | Brings someone into a ticket, or takes them out (mods only) |

Members press the button and fill in a short form, and the bot creates a private channel that only they and the moderators can see. Only moderators can close a ticket. When one is closed, the whole conversation is saved as a `.txt` transcript in the mod-log channel.

## Running your own copy

You'll run ClankBot with your own bot account. It only stays online while it's running on your computer (or a server).

### 1. Install Python and download the code
1. Install [Python](https://www.python.org/downloads/) 3.10 or newer. On Windows, tick **Add Python to PATH** during the install.
2. Download this repository (**Code → Download ZIP**, then unzip it) or clone it with git.
3. Open a terminal in the project folder and install the libraries:
   ```
   py -m pip install -r requirements.txt
   ```
   On Mac or Linux, use `python3` instead of `py` here and in step 5.

### 2. Create the bot in the Discord Developer Portal
1. Go to the [Developer Portal](https://discord.com/developers/applications) and click **New Application**. Give it a name.
2. Open the **Bot** tab:
   - Click **Reset Token** and copy the token. Keep it secret: anyone with it can control your bot.
   - Under **Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content Intent**, then **Save Changes**. The bot won't start without them.
3. Open the **OAuth2** tab and copy the **Client ID**.

### 3. Invite the bot to your server
Open this link, replacing `YOUR_CLIENT_ID` with your Client ID, and pick your server:
```
https://discord.com/oauth2/authorize?client_id=YOUR_CLIENT_ID&scope=bot+applications.commands&permissions=1099780181014
```
This gives the bot exactly the permissions it needs (no Administrator): View Channels, Send Messages, Embed Links, Attach Files, Read Message History, Manage Channels, Manage Roles, Timeout Members, Kick Members and Ban Members.

### 4. Set up your server
1. **Role order:** in **Server Settings → Roles**, drag the bot's role **above** the roles of the members it should moderate. Discord doesn't let bots act on people with a higher role.
2. **Moderator role:** make a role for your mods and give it **Timeout Members** (plus **Kick Members** and **Ban Members** if they should use `/kick` and `/ban`). Turn on **Allow anyone to @mention this role** so the bot can ping mods when a ticket opens.
3. **Mod-log channel:** make a private channel (for example `#mod-logs`) that only mods and the bot can see.
4. **Tickets:** make a category (for example `Tickets`) and a channel for the ticket button (for example `#support`).
5. **Join/leave channel** (optional): a channel where joins and leaves get posted.

### 5. Fill in your settings
1. Turn on Developer Mode in Discord (**User Settings → Advanced → Developer Mode**). Then you can right-click any server, channel or role and choose **Copy ID**.
2. Make a copy of `.env.example`, name it `.env`, and fill in your token and IDs. Each setting is explained in the file.
3. Start the bot:
   ```
   py bot.py
   ```
   You should see `Connected to <your bot's name>!`.
4. In Discord, run `/ticketpanel` to post the ticket button.

### Good to know
- **Data** (warnings, message counts, streaks, tickets) is saved in `data/clankbot.db`, which is created automatically. Back it up if you want to keep it.
- **Slash commands not showing up?** Put your server's ID in `GUILD_ID` and restart. They then appear instantly in that server, but only there. Without it, commands work in every server but can take a while to appear the first time.
- **Changing where commands can be used:** server admins can limit any command to certain channels or roles in **Server Settings → Integrations → your bot**.
- **`PrivilegedIntentsRequired` error:** turn on both intents from step 2 and restart.
- **Daily stats** use the time zone of the computer running the bot.
- **Never upload or share your `.env` file.** It's already in `.gitignore`, so git won't commit it.

## Project structure
```
bot.py              Starts the bot, loads the cogs, syncs slash commands
cogs/stats.py       Message counts, join/leave tracking and the stats commands
cogs/moderation.py  Warnings, auto-mutes, mutes, kicks, bans and mod logs
cogs/minigames.py   Coin flip and higher or lower
cogs/tickets.py     The ticket panel, ticket channels and transcripts
.env.example        Template for your settings (copy it to .env)
requirements.txt    The Python libraries the bot needs
```
