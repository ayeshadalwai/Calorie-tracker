// Message relay for the calorie bot, run on Cloudflare Workers (free plan).
//
// Telegram sends every message here (webhook). The helper keeps it in a D1
// database until the bot on the laptop collects it, so messages sent while the
// laptop is off are not lost after Telegram's 24-hour limit. If the laptop has
// not checked in for a minute, the helper replies "Saved" so you know it arrived.
//
// Settings (Cloudflare dashboard > Worker > Settings > Variables and Secrets):
//   BOT_TOKEN        secret  Telegram bot token
//   WEBHOOK_SECRET   secret  same value as TELEGRAM_WEBHOOK_SECRET in the bot's .env
//   RELAY_PASSWORD   secret  same value as RELAY_PASSWORD in the bot's .env
//   ALLOWED_USER_IDS text    your Telegram user ID (comma-separated for several)
// Binding: a D1 database bound under the name DB. Tables are created automatically.

const LAPTOP_OFF_AFTER_SECONDS = 60;
const MAX_BATCH = 50;
const MAX_BODY_BYTES = 256 * 1024;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      await ensureTables(env);
      if (request.method === "POST" && url.pathname === "/telegram") return await receive(request, env);
      if (request.method === "GET" && url.pathname === "/updates") return await collect(request, env, url);
      if (request.method === "POST" && url.pathname === "/ack") return await acknowledge(request, env);
      if (request.method === "GET" && url.pathname === "/") return new Response("Calorie bot relay is running.");
      return new Response("Not found", { status: 404 });
    } catch (error) {
      console.error("relay error", error && error.message);
      return new Response("Error", { status: 500 });
    }
  },
};

async function ensureTables(env) {
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS updates (update_id INTEGER PRIMARY KEY, body TEXT NOT NULL, stored_at INTEGER NOT NULL)"),
    env.DB.prepare("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"),
  ]);
}

function sameSecret(given, expected) {
  if (!given || !expected || given.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < given.length; i++) diff |= given.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

function allowedUser(env, userId) {
  const allowed = String(env.ALLOWED_USER_IDS || "").split(",").map((v) => v.trim()).filter(Boolean);
  return allowed.includes(String(userId));
}

// Telegram -> helper. Always answer 200 to Telegram once the secret matches,
// otherwise it keeps retrying the same update.
async function receive(request, env) {
  if (!sameSecret(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), env.WEBHOOK_SECRET)) {
    return new Response("Forbidden", { status: 403 });
  }
  const raw = await request.text();
  if (raw.length > MAX_BODY_BYTES) return new Response("OK");
  let update;
  try {
    update = JSON.parse(raw);
  } catch {
    return new Response("OK");
  }
  const message = update && update.message;
  if (!Number.isInteger(update && update.update_id) || !message || !message.from || !allowedUser(env, message.from.id)) {
    return new Response("OK");
  }

  const now = Math.floor(Date.now() / 1000);
  const inserted = await env.DB.prepare("INSERT OR IGNORE INTO updates (update_id, body, stored_at) VALUES (?, ?, ?)")
    .bind(update.update_id, raw, now)
    .run();

  if (inserted.meta && inserted.meta.changes > 0 && (await laptopIsOff(env, now))) {
    await telegram(env, "sendMessage", {
      chat_id: message.chat.id,
      text: "Saved. Your laptop is off, so I'll log this when it's back on.",
      reply_to_message_id: message.message_id,
    });
  }
  return new Response("OK");
}

async function laptopIsOff(env, now) {
  const row = await env.DB.prepare("SELECT value FROM meta WHERE key = 'last_collect'").first();
  return !row || now - Number(row.value) > LAPTOP_OFF_AFTER_SECONDS;
}

function authorized(request, env) {
  const header = request.headers.get("Authorization") || "";
  return header.startsWith("Bearer ") && sameSecret(header.slice(7), env.RELAY_PASSWORD);
}

// Laptop -> helper: "give me what's waiting". Also records that the laptop is on.
async function collect(request, env, url) {
  if (!authorized(request, env)) return new Response("Forbidden", { status: 403 });
  const now = Math.floor(Date.now() / 1000);
  await env.DB.prepare("INSERT INTO meta (key, value) VALUES ('last_collect', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    .bind(String(now))
    .run();
  const after = Number.parseInt(url.searchParams.get("after") || "0", 10) || 0;
  const { results } = await env.DB.prepare("SELECT body FROM updates WHERE update_id > ? ORDER BY update_id LIMIT ?")
    .bind(after, MAX_BATCH)
    .all();
  const updates = results.map((row) => JSON.parse(row.body));
  return Response.json({ ok: true, result: updates });
}

// Laptop -> helper: "I've stored everything up to this ID, delete it".
async function acknowledge(request, env) {
  if (!authorized(request, env)) return new Response("Forbidden", { status: 403 });
  let body;
  try {
    body = await request.json();
  } catch {
    return new Response("Bad request", { status: 400 });
  }
  const upTo = body && body.up_to;
  if (!Number.isInteger(upTo)) return new Response("Bad request", { status: 400 });
  await env.DB.prepare("DELETE FROM updates WHERE update_id <= ?").bind(upTo).run();
  return Response.json({ ok: true });
}

async function telegram(env, method, payload) {
  try {
    await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (error) {
    console.error("telegram call failed", method);
  }
}
