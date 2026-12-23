"""Build the user's whole food log as one self-contained HTML file.

Sent as a Telegram document by /export. It opens on a phone with no app and
no AI involved: a table of daily totals, then every meal. Built only from the
requesting user's own entries."""

from collections import OrderedDict
from datetime import UTC, date, datetime
from html import escape
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.users import FoodUser
from app.repositories import food_entry_repo, food_user_repo

_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)

_STYLE = """
body{font-family:-apple-system,system-ui,sans-serif;margin:16px;color:#1d1d1f;background:#fff}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:24px 0 8px}p{color:#6e6e73;margin:0 0 12px;font-size:14px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:7px 6px;border-bottom:1px solid #e5e5ea;text-align:left;vertical-align:top}
th{color:#6e6e73;font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}tr.day td{background:#f5f5f7;font-weight:600}
.over{color:#c0392b}.under{color:#1e8449}
"""


async def build(session: AsyncSession, user: FoodUser, now: datetime | None = None) -> tuple[str, bytes]:
    """Return (filename, html bytes) for every non-deleted entry the user owns."""
    now = now or datetime.now(UTC)
    settings = await food_user_repo.get_settings(session, user.id)
    zone = ZoneInfo(settings.timezone)
    boundary = settings.day_boundary_hour
    entries = await food_entry_repo.find_between(session, user, _EPOCH, now.replace(year=now.year + 1))

    days: OrderedDict[date, list] = OrderedDict()
    for entry in sorted(entries, key=lambda e: e.eaten_at, reverse=True):
        day = food_entry_repo.local_tracking_date(entry.eaten_at.astimezone(zone), zone, boundary)
        days.setdefault(day, []).append(entry)

    target = settings.calorie_target
    is_min = settings.target_mode == "min"
    today = food_entry_repo.local_tracking_date(now.astimezone(zone), zone, boundary)

    summary_rows = []
    meal_rows = []
    for day, day_entries in days.items():
        total = sum(e.calories or 0 for e in day_entries)
        label = escape(day.strftime("%a %d %b %Y"))
        gap = ""
        if target is not None:
            diff = target - total
            if is_min:
                gap = f'<td class="n {"under" if diff <= 0 else "over"}">{max(diff, 0)} to go</td>' if diff > 0 else '<td class="n under">reached</td>'
            else:
                gap = f'<td class="n under">{diff} left</td>' if diff >= 0 else f'<td class="n over">{-diff} over</td>'
        summary_rows.append(f'<tr><td>{label}</td><td class="n">{len(day_entries)}</td><td class="n">{total}</td>{gap}</tr>')
        meal_rows.append(f'<tr class="day"><td colspan="2">{label}</td><td class="n">{total}</td></tr>')
        for entry in reversed(day_entries):
            time_text = entry.eaten_at.astimezone(zone).strftime("%H:%M")
            calories = "" if entry.calories is None else str(entry.calories)
            meal_rows.append(f'<tr><td>{time_text}</td><td>{escape(entry.original_message or "")}</td><td class="n">{calories}</td></tr>')

    logged_days = len(days)
    all_total = sum(sum(e.calories or 0 for e in v) for v in days.values())
    average = round(all_total / logged_days) if logged_days else 0
    target_text = "no daily target set" if target is None else f"daily target {target} kcal ({'minimum' if is_min else 'maximum'})"
    gap_head = '<th class="n">Target</th>' if target is not None else ""

    body = (
        f"<h1>Food log</h1><p>{logged_days} days logged, average {average} kcal per logged day, {escape(target_text)}. "
        f"Made {escape(now.astimezone(zone).strftime('%d %b %Y %H:%M'))}.</p>"
        f'<h2>Daily totals</h2><table><tr><th>Day</th><th class="n">Meals</th><th class="n">kcal</th>{gap_head}</tr>'
        + ("".join(summary_rows) or '<tr><td colspan="4">Nothing logged yet.</td></tr>')
        + '</table><h2>Every meal</h2><table><tr><th>Time</th><th>Food</th><th class="n">kcal</th></tr>'
        + ("".join(meal_rows) or '<tr><td colspan="3">Nothing logged yet.</td></tr>')
        + "</table>"
    )
    html = (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Food log</title>'
        f"<style>{_STYLE}</style></head><body>{body}</body></html>"
    )
    return f"food-log-{today.isoformat()}.html", html.encode("utf-8")
