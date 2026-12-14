# Fra Prediction (@FraPredictbot): cook on command

A private, owner-only Telegram bot + Mini App that **cooks SportyBet Nigeria booking codes on command** from
well-analysed legs, and runs a **16-day savings rollover** on the safest games. No money is ever placed by the bot:
a booking code is a shareable slip you load on SportyBet yourself.

> Every number is an estimate, never a guarantee. 18+. Bet only what you can afford to lose.

Since 2026-12-14 (user's request: "clear the bot and make it a high standard bot that cooks on my command") the old
scanner tiers, 5-minute draw, football.com Any Team, bet analyzer, AI chat / vision, match lists, live view, history
tab and slip editing are gone from the bot and the Mini App (the code is in git history; Supabase rows are untouched).
Kept: owner lock, `/health`, settlement + result pings for every booked code, slip images, the savings ladder.

## Cooks
| Cook | What it builds | Default |
|---|---|---|
| **Normal** | standard markets: wins, double chance, draw no bet, goal Overs (match / team), GG, Asian handicap on the stronger side | 5 odds (a number = +/- 10%: 4.5-5.5) |
| **Fancy** | mostly fancy markets (below); strong standard legs only fill the gap, ratio shown | 20-50 odds |
| **Mega** | long ticket, any catalogue market, up to 50 legs (legs from 1.15) | 500-1000 odds |
| **Market** | one market (or a few) as a hard filter, no odds given: every passing match, one code, rejected count + reasons | - |

Fancy markets (SportyBet NG ids, `fancy_markets.py`): Penalty Awarded No (900987), Any / Home / Away Team to score 3
goals in a row No (60020 / 60021 / 60022), Any / Home / Away Team to lead by 3 at any time No (60302 / 60305 / 60308),
Sending Off No (146), Bookings O/U (139), Home / Away Team Total Bookings (900304 / 900305), Corners O/U (166), Home /
Away Team Corners (900300 / 900301), Clean Sheet No (31 / 32), Win to Nil No (33 / 34), Team to Score in Both Halves
(56 / 57), Goal in Both Halves (900984), Win Both Halves No (48 / 49), Win Either Half (50 / 51), Team or Any Clean
Sheet (863 / 865). Not on SportyBet NG: "both teams to be carded" (only one team's bookings per market) and "own goal".

**Quality bar** (every leg, `COOK_MIN_P` default 0.75): margin-free market probability (the feed's own outcome
probability, else the de-margined price) AND an independent stats probability: goals markets from model v2 (both
teams' last 10, Dixon-Coles Poisson; 3-in-a-row / lead-by-3 as exact counts over goal orderings), penalties / red
cards / bookings / corners from this league season's team stats (Sportradar), shrunk to the league mean. Pass = est
>= 75%, market >= 72%, stats >= 70%, plus a last-10 record rule for goal markets. Missing stats = out. Never: goal
unders / NG unless you say "under" / ask for NG, draws, half / minute goal markets, a handicap on the weaker side, two
legs from one match. Top leagues first (no domestic cups unless named, national teams FIFA top ~50); other leagues
only when the top leagues can't reach the target, tagged "wider league". Legs are ranked by estimate and added until
the total lands in the band; if it can't, the code is booked with what passed and the reply says so.

**Commands / chat** (chat is routed before anything else):
`/cook fancy` · `/cook mega` · `/cook normal 5` · `/cook mega 700 odds weekend` · `/cook normal 5 epl arsenal` ·
"cook fancy" · "sharp 5 odds today" · "give me 10 odds today" · "cook 3 odds weekend" · "cook mega 700 odds" ·
"cook me cards and no penalty 30 odds" · "give me GG selection for 20th Dec UCL". Windows: default next 48 h, today,
tomorrow, weekend, week, a date (20th Dec, Dec 20, 20/12) or a weekday. Competitions (UCL, EPL, LaLiga, Serie A,
Bundesliga, Ligue 1, UEL, UECL, Championship, Eredivisie, ...) and team names are hard filters; a competition with no
games in the window gets "no games ... nearest date it plays: ...".

Each cook books one real code at once (the command is the go-ahead) and answers in ONE message: a text loading bar
(`▰▰▰▱▱▱▱▱▱▱  30%  checking stats`) edited through the stages, then edited in place into the slip: Rules line, code,
total odds, combined estimate, first / last kick-off (WAT), legs (match, market, pick, odds, est). Buttons: Open in
SportyBet (app-open link `https://www.sportybet.com/?shareCode=CODE&c=ng`), Recook (fresh picks, used selections
excluded; edits the same message), Slip image, Menu.

## Rollover (savings ladder, `ladder.py`)
16 days, one safe code a day at **1.50-2.00** total odds (default since 2026-12-14; per-plan band 1.40-3.00), Safe =
`safety.py` (market AND stats model >= 85% each, last-10 record, top leagues without cups, no unders, full match),
1-4 legs, one per match. No safe code = the day is held (nothing staked). Template at 1,000 (planned at 1.75):
1,000 · 1,300 · 1,700 · 2,200 · 2,900 · 3,800 · 5,000 · 6,600 · 8,700 · 11,000 · 14,000 · 18,000 · 24,000 · 32,000 ·
42,000 · 55,000 -> 96,250 winning + 76,650 savings. A cut restarts 2 days back from savings. Morning code ~09:00 WAT.
Commands: `/rollover` (status) · `/rollover start [stake] [band]` · `/rollover plan [stake]` · `/rollover tickets` ·
`/rollover skip` · `/rollover stop` (asks to confirm) · chat "start rollover 1k". Stakes accept 500, 5h (h = hundred), 1k, 1.5k, ₦500, N500.

## Clean chat
Commands and chat lines are deleted after they are read; menus are edited in place (a new menu replaces the old one);
each request is one message edited from loading bar to result; `/clear` (or the Clear chat button) deletes every bot
message it tracked (ids kept per chat in Supabase, kind `chatlog`). Edit / delete errors (too old, not modified) are
ignored.

## Mini App
`/app`: **Cook** (Normal / Fancy / Mega / Market, odds, window incl. a date, competition or team, market chips, loading
bar, result card with Open in SportyBet / Recook / Slip image) and **Rollover** (status, tickets, start, 16-day table,
skip, stop). Dark navy / green, no emoji.

## API (owner initData, or `X-Admin-Token` for server checks; admin calls never message Telegram)
| Route | |
|---|---|
| `POST /api/cook` | `{mode, odds, window, leagues, markets, teams, text, exclude, used_events}` -> booked code + legs. Admin: `list: true` preview (nothing booked), `test: true` book but don't save, `async: true` job |
| `GET /api/admin/job?id=` | job status / result |
| `GET /api/cook/options` | modes, windows, market words, catalogue |
| `GET/POST /api/rollover`, `GET /api/rollover/tickets?id=`, `GET /api/ladder/plan?stake=&band=` | rollover |
| `POST /api/admin/ladder_preview {day: today / tomorrow / YYYY-MM-DD, band}` | one day's ladder code, preview |
| `POST /api/admin/ladder_week {band, days}` | job: safe code vs hold for the next 7 days, preview |
| `POST /api/slipimg`, `/slipimg/<token>.png` | slip images |
| `GET /api/admin/diag[?probe=1]` | deployed commit, relay, rate limits, cook / ladder settings |

## SportyBet relay and rate limits
Render's IP gets SportyBet's AWS WAF challenge, so every SportyBet call goes through the Supabase Edge Function
`SPORTYBET_RELAY_URL` (`?p=/api/ng/...`). SportyBet rate-limits that shared egress (`bizCode 19411`), so calls are
paced, retried with backoff, and the cook reads every cook market from the paged event list
(`factsCenter/pcUpcomingEvents?marketId=<catalogue ids>`, one call, cached 5 min) instead of one event page per match.

## Settlement
The tracker settles every booked code from the Sportradar feed: score, half-time score, corners and cards
(`match_detailsextended`), goal order and penalties awarded in regular time (`match_timeline`, used for 3 in a row,
lead by 3, penalty). Anything the feed can't settle becomes "check" (look on SportyBet), never a guess.

## Environment variables
`TELEGRAM_BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `WEBHOOK_URL` (optional on Render), `SUPABASE_URL`,
`SUPABASE_SERVICE_KEY` (durable history), `ADMIN_TOKEN` (>= 24 chars), `SPORTYBET_RELAY_URL`, `COOK_MIN_P` (0.75),
`COOK_MAX_EVENTS` (60), `COOK_MAX_WIDE` (40), `SAFE_MIN_P` (0.85, rollover), `TOP_LEAGUES_EXTRA`, `BOT_TIMEZONE`
(Africa/Lagos), `API_FOOTBALL_KEY` (optional stats fallback for the ladder). The bot sets its own command menu at
startup (`post_init`).

## Tests
```bash
python tests/run_all.py      # offline: test_cook, test_ladder, test_safety, test_model, test_early_settle,
                             # test_tracker, test_slipimg, test_webapp
```

## Files
`cook.py` engine · `cookparse.py` commands / chat -> request · `fancy_markets.py` catalogue + stats models ·
`handlers.py` Telegram · `chatlog.py` loading bar + message tracking · `webapp.py` + `webapp_static/` Mini App ·
`ladder.py` / `scanner.py` / `safety.py` rollover · `tracker.py` / `settle.py` settlement · `slipimg.py` images ·
`bookmakers.py` SportyBet adapter · `srstats.py` Sportradar · `model.py` goals model.
