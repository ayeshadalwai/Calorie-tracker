# Calorie Tracker

I wanted an easy way to track my calories and keep them somewhere, so I can look back and remember what I ate.

I didn't want to pay for a calorie app subscription. Most of them come with a lot of extra stuff I don't need. I used to ask ChatGPT, but nothing got stored.

I already have Telegram on my phone, so I use that. One message and done.

```
Me:   i drank one latte today
Bot:  Logged Latte: 130 kcal
      Today: 130 kcal
```

## What it does

- Logs what I ate from a normal message
- Uses my own numbers for food I have often
- Guesses the rest and gives a range, because it is a guess
- Fixes the same entry when I correct it
- Shows my day or my week when I ask
- Sends me my whole food log with `/export`
- Checks food I've logged before, then what GPT knows, and searches the web only for brands and restaurants
- Sends me a weekly summary and a CSV of my meals, so I have a backup
- Can hold my messages while my laptop is off and log them later (optional, uses Cloudflare)

## How it works

Telegram passes my message to a Python bot running in Docker on my laptop. OpenAI's GPT-6 Luna works out what I ate, then the bot saves it in a PostgreSQL database and adds up the total. Going by my usage so far, the AI should cost me cents a month.

My food log and keys aren't in this repo.

## Run your own

You need Docker, a Telegram bot token from @BotFather, your Telegram user ID from @userinfobot, and an OpenAI API key.

```
git clone https://github.com/ayeshadalwai/Calorie-tracker.git
cd Calorie-tracker/python-app
./scripts/setup-local.sh
```

The script asks for your keys and starts the bot. The laptop has to be on for it to reply.

## Credits

This is built on [Food Journal AI Bot](https://github.com/DurdeuVlad/calorie-intake-tracker-ai-bot) by DurdeuVlad, which did most of the heavy lifting. I made the product decisions and used Claude to write my changes.

MIT licensed, see [LICENSE](LICENSE).
