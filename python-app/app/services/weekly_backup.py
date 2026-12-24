"""Weekly CSV backup of every meal, plus a short summary of the past week.

Built entirely in code (no model call). The CSV is a plain table that opens in
Excel or Google Sheets and can be loaded back later; the summary goes in the
message that carries the file. Sent automatically on Sundays at 10:00 local
time, or the next time the bot runs after that, and on demand with /weekly."""

import asyncio
import csv
import io
import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import session_scope
from app.db.models.entries import FoodItem
from app.db.models.messaging import MessagingRoute
from app.db.models.users import FoodUser, UserSettings
from app.repositories import food_entry_repo, food_user_repo, report_delivery_repo

logger = logging.getLogger(__name__)

REPORT_TYPE = "weekly_csv"  # report_deliveries.report_type is VARCHAR(16)
SEND_WEEKDAY = 6  # Sunday
SEND_TIME = time(10, 0)
TICK_SECONDS = 60
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)

# Local clock hours: [start, end). Night wraps past midnight.
PERIODS = (
    ("morning", "5-11am", 5, 11),
    ("midday", "11am-4pm", 11, 16),
    ("evening", "4-9pm", 16, 21),
    ("night", "9pm-5am", 21, 5),
)


def _period(hour: int) -> str:
    for name, _, start, end in PERIODS:
        if (start <= hour < end) if start < end else (hour >= start or hour < end):
            return name
    return "night"


def _food_key(name: str) -> str:
    """Simple matching so "Latte", "lattes" and "latte " count as one food."""
    words = " ".join(name.lower().replace(",", " ").split())
    return words[:-1] if len(words) > 3 and words.endswith("s") and not words.endswith("ss") else words


async def top_sources(session: AsyncSession, entries, limit: int = 3) -> list[tuple[str, int]]:
    """Foods ranked by total calories. Uses each meal's itemised foods; a meal
    with no itemised calories counts under its own message."""
    ids = [e.id for e in entries]
    items = (await session.execute(select(FoodItem).where(FoodItem.entry_id.in_(ids)))).scalars().all() if ids else []
    by_entry: dict[int, list[FoodItem]] = {}
    for item in items:
        if item.calories:
            by_entry.setdefault(item.entry_id, []).append(item)
    totals: dict[str, int] = {}
    shown: dict[str, str] = {}
    for entry in entries:
        parts = [(i.name, i.calories) for i in by_entry.get(entry.id, [])] or [(entry.original_message or "", entry.calories or 0)]
        for name, kcal in parts:
            key = _food_key(name)
            if not key or not kcal:
                continue
            totals[key] = totals.get(key, 0) + kcal
            shown.setdefault(key, " ".join(name.split()).lower())
    ranked = sorted(totals, key=lambda k: (-totals[k], k))[:limit]
    return [(shown[k], totals[k]) for k in ranked]


def _cell(value: str) -> str:
    # Stop a food name like "=SUM(...)" being run as a formula by a spreadsheet.
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


async def build_csv(session: AsyncSession, user: FoodUser, settings: UserSettings, today: date) -> tuple[str, bytes]:
    zone = ZoneInfo(settings.timezone)
    entries = await food_entry_repo.find_between(session, user, _EPOCH, datetime.now(UTC) + timedelta(days=1))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["date", "time", "food", "kcal"])
    for entry in entries:
        local = entry.eaten_at.astimezone(zone)
        day = food_entry_repo.local_tracking_date(local, zone, settings.day_boundary_hour)
        writer.writerow([day.isoformat(), local.strftime("%H:%M"), _cell(" ".join((entry.original_message or "").split())), "" if entry.calories is None else entry.calories])
    # UTF-8 with BOM so Excel shows non-English food names correctly.
    return f"calorie-log-{today.isoformat()}.csv", out.getvalue().encode("utf-8-sig")


async def summary_text(session: AsyncSession, user: FoodUser, settings: UserSettings, first_day: date, last_day: date) -> str:
    zone = ZoneInfo(settings.timezone)
    start, _ = food_entry_repo.day_bounds(first_day, zone, settings.day_boundary_hour)
    _, end = food_entry_repo.day_bounds(last_day, zone, settings.day_boundary_hour)
    entries = await food_entry_repo.find_between(session, user, start, end)
    span = f"{first_day.strftime('%d %b')} to {last_day.strftime('%d %b')}"
    if not entries:
        return f"Nothing logged from {span}."

    total = sum(e.calories or 0 for e in entries)
    days_logged = len({food_entry_repo.local_tracking_date(e.eaten_at.astimezone(zone), zone, settings.day_boundary_hour) for e in entries})
    by_period = {name: 0 for name, *_ in PERIODS}
    for entry in entries:
        by_period[_period(entry.eaten_at.astimezone(zone).hour)] += entry.calories or 0
    labels = {name: label for name, label, *_ in PERIODS}
    top = max(by_period, key=lambda name: by_period[name])
    share = round(100 * by_period[top] / total) if total else 0

    lines = [
        f"{span}: {days_logged} of 7 days logged, average {round(total / days_logged)} kcal per logged day.",
        f"You ate the most in the {top} ({labels[top]}): {by_period[top]} kcal, {share}% of the week.",
        " | ".join(f"{name.capitalize()} {by_period[name]}" for name, *_ in PERIODS),
    ]
    top_foods = await top_sources(session, entries)
    if top_foods:
        lines.append("Top sources: " + ", ".join(f"{name} {kcal}" for name, kcal in top_foods) + " kcal.")
    if settings.calorie_target is not None:
        lines.append(f"Target: {settings.calorie_target} kcal a day.")
    return "\n".join(lines)


async def build(session: AsyncSession, user: FoodUser, now: datetime, scheduled: bool) -> tuple[str, bytes, str]:
    """Return (filename, csv bytes, caption). A scheduled send covers the seven
    days before the send day; an on-demand one covers the last seven days."""
    settings = await food_user_repo.get_settings(session, user.id)
    zone = ZoneInfo(settings.timezone)
    today = food_entry_repo.local_tracking_date(now.astimezone(zone), zone, settings.day_boundary_hour)
    last_day = today - timedelta(days=1) if scheduled else today
    summary = await summary_text(session, user, settings, last_day - timedelta(days=6), last_day)
    filename, data = await build_csv(session, user, settings, today)
    caption = f"{'Weekly backup' if scheduled else 'Backup'}: all your meals so far.\n{summary}"
    return filename, data, caption[:1024]  # Telegram caption limit


def latest_send_date(now_local: datetime) -> date | None:
    """The most recent Sunday whose 10:00 has passed, so a laptop that was off
    on Sunday morning sends once the next time it runs."""
    days_back = (now_local.weekday() - SEND_WEEKDAY) % 7
    sunday = now_local.date() - timedelta(days=days_back)
    if datetime.combine(sunday, SEND_TIME, tzinfo=now_local.tzinfo) > now_local:
        sunday -= timedelta(days=7)
    return sunday


async def run_once(frontend, now: datetime | None = None) -> int:
    """Send any weekly backups that are due. Returns how many were sent."""
    now = now or datetime.now(UTC)
    sent = 0
    async with session_scope() as session:
        routes = (await session.execute(select(MessagingRoute).where(MessagingRoute.provider == "telegram"))).scalars().all()
    for route in routes:
        async with session_scope() as session:
            user = await session.get(FoodUser, route.user_id)
            if user is None:
                continue
            settings = await food_user_repo.get_settings(session, user.id)
            send_date = latest_send_date(now.astimezone(ZoneInfo(settings.timezone)))
            if not await food_entry_repo.find_between(session, user, _EPOCH, now + timedelta(days=1)):
                continue  # nothing to back up yet
            if await report_delivery_repo.claim(session, user.id, REPORT_TYPE, send_date) == 0:
                continue
            filename, data, caption = await build(session, user, now, scheduled=True)
            try:
                await frontend.send_document(route.conversation_id, filename, data, caption, silent=True)
            except Exception:  # not committed, so the claim is retried next tick
                logger.warning("Weekly backup send failed; will retry", exc_info=True)
                await session.rollback()
                continue
            await session.commit()
            sent += 1
    return sent


async def run_forever(frontend, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await run_once(frontend)
        except Exception:  # a bad tick must not stop the scheduler
            logger.exception("Weekly backup tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=TICK_SECONDS)
        except TimeoutError:
            pass
