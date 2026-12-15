"""Telegram handlers: owner lock, Cook (normal / fancy / mega / one market), Rollover (savings ladder), slip images,
clean chat (one message per request with a loading bar, edited in place; user commands deleted; /clear)."""
from __future__ import annotations

import html
import logging
import re
import secrets
from datetime import datetime

from telegram import (BotCommand, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, MenuButtonWebApp, Update,
                      WebAppInfo)
from telegram.constants import ParseMode
from telegram.ext import (Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

import config
import cookparse
import ladder
from bookmakers import BookingError, sportybet_share_url
from chatlog import Progress, Ticker
from fmt import RULE, STATUS_LABEL
from services import TZ, Services
from slipimg import TELEGRAM_PHOTO_MAX, png_size

log = logging.getLogger(__name__)
RG = "<i>Estimates, not guarantees. 18+.</i>"
MENU_TEXT = (
    "<b>Fra Prediction</b> · cook on command\n"
    f"{RULE}\n"
    "<b>Normal</b>   standard markets, about your odds\n"
    "<b>Fancy</b>    no penalty, cards, 3 in a row ... 20-50 odds\n"
    "<b>Mega</b>     long ticket, 500-1000 odds\n"
    "<b>Rollover</b> 16-day savings ladder, 1.50-2.00 a day\n"
    f"{RULE}\n"
    "Or type it: <code>sharp 5 odds today</code> · <code>cook fancy</code> · <code>cook mega 700 odds</code> · "
    "<code>GG for 20th Dec UCL</code> · <code>cards and no penalty 30 odds</code> · <code>start rollover 5h</code>\n"
    + RG)


def svc(ctx: ContextTypes.DEFAULT_TYPE) -> Services:
    return ctx.application.bot_data["services"]


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def app_url() -> str | None:
    base = config.PUBLIC_BASE_URL
    return f"{base}/app" if base.startswith("https://") else None


# ---------------------------------------------------------------- owner lock
async def owner_gate(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None:
        raise ApplicationHandlerStop
    s = svc(ctx)
    owner = config.OWNER_TELEGRAM_ID or s.storage.get_owner()
    if owner is None:
        msg = update.effective_message
        if msg and msg.text and msg.text.split()[0].split("@")[0] == "/start" and s.storage.claim_owner(user.id):
            log.info("Owner claimed by first /start")
            return
        raise ApplicationHandlerStop
    if user.id != owner:
        raise ApplicationHandlerStop       # private bot: everyone else is ignored


# ---------------------------------------------------------------- chat hygiene
async def _track(ctx, chat_id: int, msg) -> None:
    log_ = getattr(svc(ctx), "chatlog", None)
    if log_ is not None and msg is not None and getattr(msg, "message_id", None):
        await log_.add(chat_id, msg.message_id)


async def _delete(ctx, chat_id: int, ids) -> None:
    ids = [int(i) for i in ids if i]
    if not ids:
        return
    try:
        for i in range(0, len(ids), 100):
            await ctx.bot.delete_messages(chat_id, ids[i:i + 100])
    except Exception:
        for mid in ids:                    # older Bot API / mixed failures: one by one, silently
            try:
                await ctx.bot.delete_message(chat_id, mid)
            except Exception:
                pass


async def _drop_user_msg(update: Update, ctx) -> None:
    """Delete the user's command / chat line (private chats: allowed within 48 h)."""
    m = update.effective_message
    if m is not None and update.callback_query is None:
        try:
            await m.delete()
        except Exception:
            pass


async def _send(ctx, chat_id: int, text: str, kb=None):
    msg = await ctx.bot.send_message(chat_id, text[:4096], parse_mode=ParseMode.HTML, reply_markup=kb,
                                     disable_web_page_preview=True)
    await _track(ctx, chat_id, msg)
    return msg


async def _edit(q_or_msg, text: str, kb=None) -> bool:
    try:
        if hasattr(q_or_msg, "edit_message_text"):
            await q_or_msg.edit_message_text(text[:4096], parse_mode=ParseMode.HTML, reply_markup=kb,
                                             disable_web_page_preview=True)
        else:
            await q_or_msg.edit_text(text[:4096], parse_mode=ParseMode.HTML, reply_markup=kb,
                                     disable_web_page_preview=True)
        return True
    except Exception as exc:
        return "not modified" in str(exc).lower()


def _menus(ctx) -> dict:
    return ctx.application.bot_data.setdefault("menus", {})


async def _show_menu(ctx, chat_id: int, text: str, kb, edit_msg=None) -> None:
    """Menus are edited in place; a new menu replaces (deletes) the previous one."""
    menus = _menus(ctx)
    if edit_msg is not None and await _edit(edit_msg, text, kb):
        menus[chat_id] = edit_msg.message_id
        return
    old = menus.get(chat_id)
    msg = await _send(ctx, chat_id, text, kb)
    menus[chat_id] = msg.message_id
    if old and old != msg.message_id:
        await _delete(ctx, chat_id, [old])


def main_kb() -> Kb:
    rows = [[Btn("Normal 5 odds", callback_data="C|normal"), Btn("Fancy 20-50", callback_data="C|fancy")],
            [Btn("Mega 500-1000", callback_data="C|mega"), Btn("Rollover", callback_data="RO|menu")]]
    url = app_url()
    last = [Btn("Clear chat", callback_data="X|clear")]
    if url:
        last.insert(0, Btn("Open app", web_app=WebAppInfo(url)))
    rows.append(last)
    return Kb(rows)


# ---------------------------------------------------------------- commands
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat.id
    await _drop_user_msg(update, ctx)
    await _show_menu(ctx, chat, MENU_TEXT, main_kb())


async def clear_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _drop_user_msg(update, ctx)
    await _clear(ctx, update.effective_chat.id)


async def _clear(ctx, chat: int) -> None:
    log_ = svc(ctx).chatlog
    ids = await log_.all(chat)
    menus = _menus(ctx)
    if menus.get(chat):
        ids.append(menus.pop(chat))
    await _delete(ctx, chat, ids)
    await log_.remove(chat, ids)
    await _show_menu(ctx, chat, MENU_TEXT, main_kb())


async def cook_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat.id
    args = " ".join(ctx.args or []).strip()
    await _drop_user_msg(update, ctx)
    if not args:
        await _show_menu(ctx, chat, MENU_TEXT, main_kb())
        return
    req = cookparse.parse(args, command=True)
    await run_cook(ctx, chat, req)


async def free_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    text = (msg.text or "").strip()
    chat = update.effective_chat.id
    if not text:
        return
    ri = rollover_intent(text)
    if ri:
        await _drop_user_msg(update, ctx)
        await rollover_action(ctx, chat, ri["action"], ri.get("stake"), ri.get("band"))
        return
    if re.fullmatch(r"(?i)\s*(clear|clear chat|clean chat)\s*", text):
        await _drop_user_msg(update, ctx)
        await _clear(ctx, chat)
        return
    req = cookparse.parse(text)
    await _drop_user_msg(update, ctx)
    if req is None:
        await _show_menu(ctx, chat, "I cook codes on command. Pick one or type what you want.\n" + MENU_TEXT,
                         main_kb())
        return
    await run_cook(ctx, chat, req)


# ---------------------------------------------------------------- cook
def _pct(p) -> str:
    if p is None:
        return "-"
    return f"{p * 100:.1f}%" if p >= 0.001 else f"{p * 100:.3f}%"


def _odds(x: float) -> str:
    return f"{x:,.2f}"


def _short(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n - 1].rstrip() + "."


def cook_text(res: dict, compact: bool | None = None) -> str:
    legs = res.get("legs") or []
    req = res.get("request") or {}
    compact = len(legs) > 14 if compact is None else compact
    head = [f"<b>{esc(res.get('label') or 'Cook')}</b>" + (" · booked" if res.get("code") else ""),
            f"<i>{esc(res.get('rules', ''))}</i>"]
    if res.get("code"):
        head.append(f"Code       <code>{esc(res['code'])}</code>")
    elif res.get("book_error"):
        head.append(f"Booking    failed: {esc(res['book_error'])}")
    tgt = res.get("target")
    head.append(f"Odds       <b>{_odds(res.get('total_odds') or 0)}</b>"
                + (f"  (target {cookparse._fmt(tgt[0])}-{cookparse._fmt(tgt[1])})" if tgt else ""))
    legs_line = f"Legs       {len(legs)}"
    if res.get("mode") == "fancy" and legs:
        legs_line += f" · fancy {res.get('fancy_legs', 0)}/{len(legs)}"
    head.append(legs_line)
    head.append(f"Estimate   {_pct(res.get('est_prob'))}  <i>(estimates, not guarantees)</i>")
    if legs:
        head.append(f"Kickoff    {esc(res['first_kickoff'])}" + (
            f" to {esc(res['last_kickoff'])}" if res["last_kickoff"] != res["first_kickoff"] else "") + " WAT")
    lines = head + [RULE]
    body = []
    for i, l in enumerate(legs, 1):
        tag = (" · wider league" if l.get("wide") else "") + (" · under-type" if l.get("under_type") else "")
        ko = (l.get("kickoff_local") or "")[-5:]
        if compact:
            body.append(f"{i}. {esc(_short(l['home'], 14))} v {esc(_short(l['away'], 14))} · "
                        f"{esc(_short(l['pick'], 30))} <b>{l['odds']:.2f}</b> · {l['est'] * 100:.0f}%{tag}")
        else:
            body.append(f"{i}. <b>{esc(l['home'])} v {esc(l['away'])}</b> · {esc(ko)}\n"
                        f"    {esc(l['market'])}: {esc(l['pick'])}  <b>{l['odds']:.2f}</b> · est {l['est'] * 100:.0f}%{tag}")
    tail = []
    for n in res.get("notes") or []:
        tail.append(f"<i>{esc(n)}</i>")
    rej = res.get("rejected") or {}
    if rej and (res.get("mode") == "market" or not res.get("reached")):
        tail.append("<i>Rejected matches: " + esc(", ".join(f"{k} {v}" for k, v in list(rej.items())[:5])) + "</i>")
    tail.append(RG)
    text = "\n".join(lines + body + [RULE] + tail)
    while len(text) > 4000 and body:
        body = body[:-1]
        more = len(legs) - len(body)
        text = "\n".join(lines + body + [f"... +{more} more (see Slip image)", RULE] + tail)
    return text


def cook_kb(res: dict, tok: str) -> Kb:
    rows = []
    if res.get("code"):
        rows.append([Btn("Open in SportyBet", url=sportybet_share_url(res["code"]))])
    row = [Btn("Recook", callback_data=f"R|{tok}")]
    if res.get("record_id"):
        row.append(Btn("Slip image", callback_data=f"IMG|h|{res['record_id']}"[:64]))
    elif res.get("code"):
        row.append(Btn("Slip image", callback_data=f"IMG|c|{res['code']}"[:64]))
    rows.append(row)
    rows.append([Btn("Menu", callback_data="M|home")])
    return Kb(rows)


def _cooks(ctx) -> dict:
    return ctx.application.bot_data.setdefault("cooks", {})


async def run_cook(ctx, chat: int, req: cookparse.CookRequest | None, edit_msg=None, tok: str | None = None) -> None:
    s = svc(ctx)
    if req is None:
        await _show_menu(ctx, chat, MENU_TEXT, main_kb())
        return
    store = _cooks(ctx)
    prev = store.get(tok) if tok else None
    tok = tok or secrets.token_urlsafe(6)
    title = f"Cooking {req.label().replace(' cook', '').lower()} {req.target_text() if req.has_target else ''}".strip()
    p = Progress(ctx.bot, chat, title, message=edit_msg, chatlog=s.chatlog)
    if edit_msg is not None and _menus(ctx).get(chat) == edit_msg.message_id:
        _menus(ctx).pop(chat, None)                 # the menu became this slip
    await p.start("reading SportyBet")
    exclude = set(prev["exclude"]) if prev else set()
    used = set(prev["used"]) if prev else set()
    try:
        from webapp import live_cook_events
        res = await s.cooker.cook(req, exclude=exclude, used_events=used, progress=p.update,
                                  avoid_events=await live_cook_events(s))
        if res.get("legs"):
            await p.update(96, "booking on SportyBet")
            res = await s.cooker.book(res)
            from webapp import record_cook
            await record_cook(s, res)
    except Exception as exc:
        log.warning("cook failed: %s", exc, exc_info=True)
        res = {"ok": False, "error": "Cooking failed on my side. Tap Recook to try again."}
    store[tok] = {"req": req, "exclude": exclude | {f"{l['event_id']}|{l['market_id']}|{l['specifier']}|{l['outcome_id']}"
                                                    for l in res.get("legs") or []},
                  "used": used | {l["event_id"] for l in res.get("legs") or []}}
    while len(store) > 40:
        store.pop(next(iter(store)))
    if not res.get("legs"):
        text = (f"<b>{esc(req.label())}</b>\n<i>{esc(cookparse.describe(req))}</i>\n{RULE}\n"
                f"{esc(res.get('error') or 'Nothing passed the bar.')}")
        rej = res.get("rejected") or {}
        if rej:
            text += "\n<i>Rejected: " + esc(", ".join(f"{k} {v}" for k, v in list(rej.items())[:5])) + "</i>"
        if res.get("matches_checked"):
            text += f"\n<i>{res['matches_checked']} matches checked.</i>"
        await p.finish(text, Kb([[Btn("Recook", callback_data=f"R|{tok}"), Btn("Menu", callback_data="M|home")]]))
        return
    await p.finish(cook_text(res), cook_kb(res, tok))


# ---------------------------------------------------------------- rollover (savings ladder)
_RO = re.compile(r"\b(rollover|roll\s*over|ladder|savings\s*plan)\b", re.I)


def rollover_intent(text: str) -> dict | None:
    t = (text or "").strip()
    if not _RO.search(t):
        return None
    low = t.lower()
    out: dict = {"stake": ladder.parse_amount(t)}
    try:
        b = ladder.parse_band(t)
        if b:
            out["band"] = b
    except ValueError:
        pass
    if re.search(r"\b(stop|end|cancel|quit)\b", low):
        out["action"] = "stop"
    elif re.search(r"\bskip\b", low):
        out["action"] = "skip"
    elif re.search(r"\btickets?\b|\bhistory\b|\bdays\b", low):
        out["action"] = "tickets"
    elif re.search(r"\b(plan|table|template|breakdown)\b", low) and not re.search(r"\b(start|begin|launch)\b", low):
        out["action"] = "plan"
    elif re.search(r"\b(start|begin|launch|run|create|new|open)\b", low):
        out["action"] = "start"
    else:
        out["action"] = "status"
    return out


def ro_kb(active: bool, locked: bool = False) -> Kb:
    """locked: today's code is marked booked, so Skip today is hidden."""
    if active:
        rows = [[Btn("Tickets", callback_data="RO|tickets"), Btn("Plan table", callback_data="RO|plan")],
                ([] if locked else [Btn("Skip today", callback_data="RO|skip")]) + [Btn("Stop plan", callback_data="RO|stopq")]]
    else:
        rows = [[Btn("Start with 1,000", callback_data="RO|start|1000"),
                 Btn("Start with 5,000", callback_data="RO|start|5000")],
                [Btn("Plan table", callback_data="RO|plan")]]
    rows.append([Btn("Refresh", callback_data="RO|menu"), Btn("Menu", callback_data="M|home")])
    return Kb(rows)


def ladder_status_text(rec: dict | None) -> str:
    band = ladder.band_of(rec["data"]) if rec else ladder.DEFAULT_BAND
    if not rec:
        tot = ladder.totals(1000, band)
        return (f"<b>Rollover</b> · savings ladder\n<i>{esc(ladder.rules_line(band))}</i>\n{RULE}\n"
                f"No plan running.\n16 days, one safe {ladder.band_text(band)} code a day. At 1,000: "
                f"{tot['final_return']:,.0f} winning + {tot['savings']:,.0f} savings if every day lands at "
                f"{tot['plan_odds']:.2f}.\nStart: tap a button or type <code>start rollover 2k</code> "
                f"(another band: <code>start rollover 1k 1.5-1.8</code>).\n{RG}")
    d = rec["data"]
    st = {"active": "RUNNING", "completed": "COMPLETE", "busted": "ENDED", "stopped": "STOPPED"}.get(
        rec["status"], rec["status"].upper())
    lines = [f"<b>Rollover</b> · {st} · code {ladder.band_text(band)} a day",
             f"<i>{esc(ladder.rules_line(band))}</i>", RULE,
             f"Start      {d['start']:,.0f}",
             f"Day        {min(d['current_day'], ladder.DAYS)}/{ladder.DAYS}",
             f"Stake      {float(d.get('value') or 0):,.0f}",
             f"Savings    {float(d.get('savings') or 0):,.0f}",
             f"Restarts   {int(d.get('restarts') or 0)}", RULE]
    for x in d.get("log", [])[-6:]:
        stl = STATUS_LABEL.get(x["status"], str(x["status"]).replace("_", " ").upper())
        if x.get("held"):
            stl = "HELD"
        lines.append(f"Day {x['day']} · {esc(x['date'])} · <b>{esc(stl)}</b>"
                     + (f" · <code>{esc(x['code'])}</code>" if x.get("code") else "")
                     + (f" · {x['total_odds']:.2f}" if x.get("total_odds") else ""))
    if not d.get("log"):
        lines.append("No day yet: the first code comes at about 09:00 WAT.")
    lines.append(RG)
    return "\n".join(lines)


def tickets_text(plan: dict, tickets: list[dict]) -> str:
    d = plan["data"]
    lines = [f"<b>Rollover tickets</b> · start {d['start']:,.0f} · savings {float(d.get('savings') or 0):,.0f}", RULE]
    if not tickets:
        lines.append("No tickets yet.")
    for t in tickets[-12:]:
        st = t["status"]
        lab = STATUS_LABEL.get(st, st.replace("_", " ").upper())
        lines.append(f"Day {t['day']} · {esc(t['date'])} · <b>{esc(lab)}</b>"
                     + (f" · <code>{esc(t['code'])}</code>" if t.get("code") else "")
                     + (f" · {(t.get('effective_odds') or t['total_odds'] or 0):.2f}" if t.get("total_odds") else "")
                     + (f" · stake {t['stake']:,.0f}" if t.get("stake") else ""))
        for l in (t.get("legs") or [])[:4]:
            lines.append(f"    {esc(STATUS_LABEL.get(l.get('status') or 'pending', 'RUNNING'))} · "
                         f"{esc(_short(l.get('home', ''), 16))} v {esc(_short(l.get('away', ''), 16))} · "
                         f"{esc(l.get('pick', ''))} {(l.get('odds') or 0):.2f}")
    lines.append(RG)
    text = "\n".join(lines)
    return text[:4000]


async def rollover_action(ctx, chat: int, action: str, stake=None, band=None, edit_msg=None) -> None:
    s = svc(ctx)
    tr = s.tracker
    try:
        act = await tr.active_rollover()
    except Exception:
        await _show_menu(ctx, chat, "The history store didn't answer just now. Tap Refresh.", ro_kb(False), edit_msg)
        return
    if action in ("menu", "status"):
        await _show_menu(ctx, chat, ladder_status_text(act), ro_kb(bool(act), tr.day_locked(act)), edit_msg)
        return
    if action == "plan":
        b = band or (ladder.band_of(act["data"]) if act else None)
        st = stake or (act["data"]["start"] if act else 1000)
        try:
            st = ladder.check_start(st)
        except ValueError as exc:
            st = 1000
        text = esc(ladder.plan_table_text(st, html=False, band=b))
        await _show_menu(ctx, chat, text + "\n", ro_kb(bool(act)), edit_msg)
        return
    if action == "tickets":
        if not act:
            plans = await tr.rollovers(1)
            act = plans[0] if plans else None
        if not act:
            await _show_menu(ctx, chat, "No rollover plan yet.", ro_kb(False), edit_msg)
            return
        tickets = await tr.rollover_tickets(act)
        await _show_menu(ctx, chat, tickets_text(act, tickets), ro_kb(act["status"] == "active", tr.day_locked(act)),
                         edit_msg)
        return
    if action == "skip":
        try:
            rec = await tr.skip_day()
            text = ("Today skipped: nothing staked, the plan stays on the same day." if rec else
                    "No rollover is running.")
        except ValueError as exc:
            text = esc(str(exc))
        act = await tr.active_rollover()
        await _show_menu(ctx, chat, text + "\n\n" + ladder_status_text(act), ro_kb(bool(act), tr.day_locked(act)),
                         edit_msg)
        return
    if action == "stopq":
        await _show_menu(ctx, chat, "Stop the rollover plan? Codes already booked stay on SportyBet.",
                         Kb([[Btn("Yes, stop it", callback_data="RO|stop"), Btn("Keep it", callback_data="RO|menu")]]),
                         edit_msg)
        return
    if action == "stop":
        rec = await tr.stop_rollover()
        text = "Rollover stopped." if rec else "No rollover is running."
        await _show_menu(ctx, chat, text + "\n\n" + ladder_status_text(None), ro_kb(False), edit_msg)
        return
    if action == "start":
        log.info("rollover start tapped: stake %s, band %s, plan running %s", stake, band, bool(act))
        if act:
            await _show_menu(ctx, chat, "A rollover plan is already running.\n\n" + ladder_status_text(act),
                             ro_kb(True), edit_msg)
            return
        try:
            st = ladder.check_start(stake)
            b = ladder.check_band(*band) if band else ladder.DEFAULT_BAND
        except ValueError as exc:
            await _show_menu(ctx, chat, esc(str(exc)), ro_kb(False), edit_msg)
            return
        if edit_msg is not None and _menus(ctx).get(chat) == edit_msg.message_id:
            _menus(ctx).pop(chat, None)
        p = Progress(ctx.bot, chat, f"Starting rollover {st:,.0f} · {ladder.band_text(b)}", message=edit_msg,
                     chatlog=s.chatlog)
        await p.start("reading SportyBet")
        try:
            with Ticker(p, ["reading SportyBet", "checking team stats", "applying safe rules", "searching combos",
                            "booking"], 45):
                rec, day = await tr.create_ladder(st, band=b, push=False)
        except ValueError as exc:
            await p.finish(esc(str(exc)), ro_kb(False))
            return
        except Exception as exc:
            log.warning("ladder start failed (stake %s, band %s): %s: %s", st, b, type(exc).__name__, exc,
                        exc_info=True)
            await p.finish(f"Starting the plan failed on my side ({esc(type(exc).__name__)}). Nothing was booked. "
                           "Tap Start again in a minute.", ro_kb(False))
            return
        rec = await tr.history.get(rec["id"]) or rec
        d = rec["data"]
        if day and day.get("slip_id"):
            slip = await tr.history.get(day["slip_id"])
            from tracker import day_markup, ladder_day_text
            res = {"legs": (slip or {}).get("data", {}).get("legs") or [], "total_odds": day["total_odds"],
                   "est_prob": day["est_prob"], "note": day.get("note", "")}
            await p.finish(ladder_day_text(d, res, day.get("code") or ""),
                           day_markup(day["slip_id"], bool(day.get("code")), day.get("code")))
            try:
                await tr.set_day_msg(day["slip_id"], getattr(p.msg, "message_id", None))
            except Exception as exc:
                log.info("day message id not saved: %s", exc.__class__.__name__)
        elif day and day.get("status") == "no_slip":
            await p.finish(f"<i>{esc(ladder.rules_line(b))}</i>\nPlan started at {st:,.0f}.\n"
                           f"<b>{esc(ladder.hold_text(b))}</b>\n{esc(day.get('note', ''))[:300]}\n"
                           "Next try tomorrow at about 09:00 WAT.", ro_kb(True))
        else:
            await p.finish(f"Plan started at {st:,.0f}. The first code comes tomorrow at about 09:00 WAT.\n\n"
                           + ladder_status_text(rec), ro_kb(True))
        return


async def rollover_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat.id
    args = " ".join(ctx.args or []).strip()
    await _drop_user_msg(update, ctx)
    ri = rollover_intent("rollover " + args) or {"action": "status"}
    if re.match(r"(?i)\s*(ladder|start)\b", args) and ri["action"] == "status":
        ri["action"] = "start"
    await rollover_action(ctx, chat, ri["action"], ri.get("stake"), ri.get("band"))


# ---------------------------------------------------------------- slip images
async def _slip_image(q, ctx, kind: str, key: str) -> None:
    s = svc(ctx)
    imgs = s.slipimg
    spec = await imgs.spec_for(kind, key)
    chat = q.message.chat_id
    if not spec or not spec.get("legs"):
        await q.answer("That slip isn't available any more.", show_alert=False)
        return
    await q.answer("Drawing the slip...")
    try:
        png, _ = await imgs.render(spec)
        w, h = png_size(png)
        name = imgs.filename(spec)
        if max(w, h) > TELEGRAM_PHOTO_MAX:
            msg = await ctx.bot.send_document(chat, document=png, filename=name, caption=imgs.caption(spec))
        else:
            msg = await ctx.bot.send_photo(chat, photo=png, filename=name, caption=imgs.caption(spec))
        await _track(ctx, chat, msg)
    except Exception as exc:
        log.warning("slip image failed: %s", exc, exc_info=True)


# ---------------------------------------------------------------- booked by the owner
async def _mark_booked(q, ctx, slip_id: str) -> None:
    """Booked tap under a rollover day: owner only (owner_gate already drops everyone else; checked again here).
    Saves the time, then the button reads 'Booked (HH:MM WAT)', does nothing, and Skip today is gone."""
    from tracker import day_markup
    owner = config.OWNER_TELEGRAM_ID or svc(ctx).storage.get_owner()
    if not q.from_user or q.from_user.id != owner:
        try:
            await q.answer("Only the owner can mark this.", show_alert=False)
        except Exception:
            pass
        return
    try:
        res = await svc(ctx).tracker.mark_booked(slip_id)
    except ValueError as exc:
        await q.answer(str(exc)[:180], show_alert=True)
        return
    slip = res["slip"]
    try:
        await q.answer("Marked as booked. The code is locked for today.")
    except Exception:
        pass
    try:
        await q.edit_message_reply_markup(day_markup(slip["id"], True, slip["data"].get("code"), res["booked_at"]))
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            log.info("booked edit failed: %s", str(exc)[:120])
    if q.message is not None and res.get("entry") is not None and not res["entry"].get("msg_id"):
        try:
            await svc(ctx).tracker.set_day_msg(slip["id"], q.message.message_id)
        except Exception:
            pass


# ---------------------------------------------------------------- callbacks
async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    data = q.data or ""
    parts = data.split("|")
    chat = q.message.chat_id if q.message else update.effective_chat.id
    kind = parts[0]
    if kind == "IMG" and len(parts) >= 3:
        await _slip_image(q, ctx, parts[1], parts[2])
        return
    if kind == "NOOP":
        try:
            await q.answer()
        except Exception:
            pass
        return
    if kind == "BK" and len(parts) > 1:
        await _mark_booked(q, ctx, parts[1])
        return
    try:
        await q.answer()
    except Exception:
        pass
    if kind == "M":
        await _show_menu(ctx, chat, MENU_TEXT, main_kb(), q.message)
    elif kind == "X":
        await _clear(ctx, chat)
    elif kind == "C" and len(parts) > 1:
        req = cookparse.parse(parts[1], command=True)
        await run_cook(ctx, chat, req, edit_msg=q.message)
    elif kind == "R" and len(parts) > 1:
        prev = _cooks(ctx).get(parts[1])
        if not prev:
            await _edit(q.message, "That cook expired (the bot restarted). Pick a cook again.", main_kb())
            return
        await run_cook(ctx, chat, prev["req"], edit_msg=q.message, tok=parts[1])
    elif kind == "RO" and len(parts) > 1:
        stake = float(parts[2]) if len(parts) > 2 and re.fullmatch(r"\d+(\.\d+)?", parts[2]) else None
        await rollover_action(ctx, chat, parts[1], stake, None, edit_msg=q.message)
    elif kind == "HB" and len(parts) > 1:
        try:
            rec = await svc(ctx).tracker.book_record(parts[1])
            code = rec["data"].get("code")
            from tracker import day_markup
            await q.edit_message_reply_markup(day_markup(parts[1], bool(code), code, rec["data"].get("user_booked_at")))
        except (BookingError, ValueError) as exc:
            await q.answer(str(exc)[:180], show_alert=True)


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Handler error: %s", ctx.error, exc_info=ctx.error)


async def post_init(app: Application) -> None:
    try:
        await app.bot.set_my_commands([
            BotCommand("start", "Menu"), BotCommand("cook", "Cook: /cook fancy · /cook mega · /cook normal 5"),
            BotCommand("rollover", "Rollover: /rollover start 5h (or 1k) · plan · tickets · skip · stop"),
            BotCommand("clear", "Clear the chat"), BotCommand("help", "How it works"),
        ])
    except Exception as exc:
        log.warning("set_my_commands failed: %s", exc.__class__.__name__)
    url = app_url()
    if url:
        button = MenuButtonWebApp(text="Open", web_app=WebAppInfo(url))
        try:
            await app.bot.set_chat_menu_button(menu_button=button)
            owner = config.OWNER_TELEGRAM_ID or app.bot_data["services"].storage.get_owner()
            if owner:
                await app.bot.set_chat_menu_button(chat_id=owner, menu_button=button)
        except Exception as exc:
            log.warning("Could not set chat menu button: %s", exc)


def register(app: Application) -> None:
    app.add_handler(TypeHandler(Update, owner_gate), group=-1)
    app.add_handler(CommandHandler(["start", "help", "menu"], start))
    app.add_handler(CommandHandler("cook", cook_cmd))
    app.add_handler(CommandHandler("rollover", rollover_cmd))
    app.add_handler(CommandHandler("clear", clear_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, free_text))
    app.add_error_handler(on_error)
