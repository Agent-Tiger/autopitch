"""autopitch configuration. This is the human-edited knob file.

Everything the loop treats as fixed lives here: backend, models, budgets,
universe, fetching policy. The research agent never edits this file.

Paths. Code lives in ROOT (this folder). Everything a run writes lives
outside the code tree:
  AUTOPITCH_HOME     (default ~/.autopitch)      shared state: HTTP cache, universe, per-ticker screen caches
  AUTOPITCH_RUN_DIR  (default $HOME/runs/default) one run: pitches/, funnel/, leaderboard, call ledger
Each research or rank job gets its own RUN_DIR, so runs never overwrite each
other's funnel, leaderboard or ticker workspaces.

The rules a run is held to (horizon, market-cap band, return floor, memo cap)
come from the mandate (mandate.py, AUTOPITCH_MANDATE), not from this file.
"""
from __future__ import annotations

import os
from pathlib import Path

import mandate as _mandate

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("AUTOPITCH_HOME") or (Path.home() / ".autopitch")).resolve()
SHARED_DIR = HOME / "shared"
RUN_DIR = Path(os.environ.get("AUTOPITCH_RUN_DIR") or (HOME / "runs" / "default")).resolve()
DATA_DIR = RUN_DIR                       # run-scoped state (funnel, ledger, leaderboard)
CACHE_DIR = Path(os.environ.get("AUTOPITCH_CACHE_DIR") or (SHARED_DIR / "cache"))
PITCHES_DIR = RUN_DIR / "pitches"        # one folder per ticker


def ws_root(ticker: str) -> Path:
    """Workspace folder for a ticker inside the current run."""
    return PITCHES_DIR / ticker.upper()


def rel(p: Path) -> str:
    """A path for logs and records: relative to the run when it is inside it."""
    p = Path(p)
    for base in (RUN_DIR, HOME, ROOT):
        try:
            return p.resolve().relative_to(base).as_posix()
        except ValueError:
            continue
    return p.as_posix()


# User-supplied documents for a ticker (transcripts, notes the user owns): <RUN_DIR>/docs/<TICKER>/*.txt
TRANSCRIPTS_DIR = RUN_DIR / "docs"
# A run may bring its own universe (custom ticker list); otherwise the shared one.
UNIVERSE_TSV = (RUN_DIR / "universe.tsv") if (RUN_DIR / "universe.tsv").exists() else (SHARED_DIR / "universe.tsv")
SHORTLIST_TSV = DATA_DIR / "shortlist.tsv"

CONTACT = os.environ.get("AUTOPITCH_CONTACT", "autopitch research (set AUTOPITCH_CONTACT)")

MANDATE = _mandate.load()
# Environment variables a research process passes on to its MCP tool server.
# Never add secrets here: the tool server runs model-written code (run_python).
CHILD_ENV_PASSTHROUGH = ("AUTOPITCH_MANDATE", "AUTOPITCH_PROFILE", "FINNHUB_API_KEY", "TIINGO_API_KEY",
                         "FRED_API_KEY", "AUTOPITCH_EFFORT_PROFILE")

# ---------------------------------------------------------------------------
# Backend. "cli" drives the local Claude Code binary (`claude -p`) on your
# claude.ai subscription — no API key needed. "api" uses the Anthropic SDK and
# an ANTHROPIC_API_KEY.
# ---------------------------------------------------------------------------
BACKEND = os.environ.get("AUTOPITCH_BACKEND", "cli")     # cli | api
CLAUDE_BIN = os.environ.get("AUTOPITCH_CLAUDE_BIN", "claude")

# v2 (2026-09-29): isolate every `claude -p` call from the operator's own Claude
# Code setup. Run from the project dir, each call loaded the user's plugins
# (caveman, superpowers, task-observer), their SessionStart hooks, the skills
# listing, both CLAUDE.md files and auto-memory: ~61k tokens of prefix before
# our prompt, and "respond like caveman" text inside judge and writer context.
# Measured on one "reply OK" Sonnet call: $0.077 as run in v1 vs $0.0033
# isolated (23x). ISOLATE_CLI runs each call from an empty working directory
# with --setting-sources "" (no user/project/local settings, so no plugins or
# settings hooks) and --disable-slash-commands (no skills listing). Our own
# tools still arrive through --mcp-config / --allowedTools exactly as before.
ISOLATE_CLI = True
# Replace (True) rather than append to Claude Code's default system prompt.
# One-shot JSON/text calls (fact-check, judge, rank...) never needed Claude Code's coding-assistant prompt: replacing it
# cut a verify call 12.9k -> 9.1k tokens ($0.069 -> $0.041) with 8/8 identical verdicts (2026-10-01 replay). Tool agents keep
# the default prompt: it also carries tool-use guidance (parallel calls) and replacing it only saves ~3.7k tokens.
REPLACE_SYSTEM_PROMPT = {"tools": False, "notools": True}
AGENT_CWD = SHARED_DIR / "agent_home"    # empty on purpose: no CLAUDE.md, no memory
# Prompt-cache TTL for our calls. On a subscription the CLI writes the main
# conversation with the 1-hour TTL (writes cost 2x input) even for one-shot
# judge/verify calls that are never re-read; 5-minute writes cost 1.25x. Our
# agent turns follow each other within minutes, so 5m loses almost no hits.
CACHE_TTL = os.environ.get("AUTOPITCH_CACHE_TTL", "5m")   # "5m" | "1h" | "" (CLI default)

# ---------------------------------------------------------------------------
# Models and effort — "balanced" tiering (2026-09-27).
# Judgment roles stay on Opus 5: thesis generation, pitch writing, red team,
# judges. Gathering and checking roles use Sonnet 5, which draws ~40% of Opus's
# Pro usage per token: the base research tasks (filings, KPIs, events), the
# screen, and the claim-by-claim fact-checker. Effort drops from max to high:
# max ran agents to 60-70 turns and caused most of the 30-minute timeouts.
# The CLI accepts effort low|medium|high|max only (no "xhigh").
# ---------------------------------------------------------------------------
# 2026-09-29 (HISTORY §11): moved to the 5.5 generation. Opus 5.5 (09-22) is
# ~20-40% cheaper per task and >30% faster than Opus 5; Sonnet 5.5 (09-28) is
# ~30% faster at the same price. Both are on Pro. Gathering and checking drop
# to medium effort (the 5.5 default). JUDGE_MODEL_ALT is now Sonnet so the
# second ordering of every pairwise judgment comes from a different model
# than the Opus writer: same-model judges show self-preference.
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"

AGENT_MODEL = OPUS         # divergence (thesis generation) and the revision loop (pitch writing)
BASE_MODEL = SONNET        # base research tasks: gathering, not judgment
JUDGE_MODEL = OPUS
JUDGE_RANDOMIZE_MODEL_ORDER = True   # v2: coin-flip which model judges new-as-A (judge.pairwise)
JUDGE_MODEL_ALT = SONNET   # second ordering of every pairwise call; also the funnel's second opinion
REDTEAM_MODEL = OPUS
SCREEN_MODEL = SONNET
VERIFY_MODEL = SONNET
CHEAP_MODEL = SONNET
CARD_MODEL = SONNET        # funnel thesis cards

AGENT_EFFORT = "high"
BASE_EFFORT = "medium"
JUDGE_EFFORT = "high"
# v2 (10-01): per-role effort, defaulting to the old values so nothing changes
# until you choose. Output tokens (which include the model's thinking) were 31% of
# cost, and Anthropic's docs say Opus 5.5 at `medium` matches Opus 5 at `high` on
# coding and knowledge-work evals (not tested on stock research here). Profile
# "lean" runs thesis generation and ranking at medium; set AUTOPITCH_EFFORT_PROFILE=lean
# to try it, then compare cost and the pairwise result against the earlier ideas.
DIVERGE_EFFORT = AGENT_EFFORT     # thesis generation (4 Opus agents per idea)
RANK_EFFORT = JUDGE_EFFORT        # the ranking call that picks which thesis is built
if os.environ.get("AUTOPITCH_EFFORT_PROFILE", "standard") == "lean":
    DIVERGE_EFFORT = "medium"
    RANK_EFFORT = "medium"
REDTEAM_EFFORT = "high"
SCREEN_EFFORT = "medium"
VERIFY_EFFORT = "medium"
CARD_EFFORT = "medium"

ENABLE_FALLBACKS = True    # api backend only: server-side refusal fallbacks

PRICES_USD_PER_MTOK = {
    "claude-opus-5-5":  {"in": 4.00, "out": 20.00},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00},
    "claude-opus-5":    {"in": 5.00, "out": 25.00},
    "claude-sonnet-5":  {"in": 2.00, "out": 10.00},
    "claude-haiku-4-5": {"in": 1.00, "out": 5.00},
}
CACHE_READ_MULT = 0.10
CACHE_WRITE_MULT = 1.25       # 5-minute writes; 1-hour writes are 2.0

# ---------------------------------------------------------------------------
# Budgets — the analogue of autoresearch's fixed 5-minute training run: they
# make iterations comparable. Generous on purpose.
# ---------------------------------------------------------------------------
MAX_TOKENS_PER_TURN = 32_000
BASE_TASK_MAX_TURNS = 60
ITER_MAX_TURNS = 45
REDTEAM_MAX_TURNS = 25          # the adversary researches too
ITER_MAX_INPUT_TOKENS = 1_500_000
CLI_TIMEOUT_S = 1800            # a research agent turn
CLI_TIMEOUT_JUDGE_S = 600       # verifier / judge / ranker: a hung one must not burn an hour
# Awake-time timeout per agent mode. Three of five GTLB red teams ran into the
# old flat 30 minutes; an attack is capped at 15 now (its research budget is 15
# calls), and a timed-out agent's payloads are still salvaged.
CLI_TIMEOUT_BY_MODE = {"deep": 2700, "base": 1200, "diverge": 1500, "loop": 1800, "attack": 900, "card": 600}
# Kill an agent that has already written its terminal payload but keeps going.
PAYLOAD_DONE_GRACE_S = 150
DEEP_MAX_TURNS = 80   # deep-dive agents: the tool budget (55) forces a wrap-up before this
PAYLOAD_DONE_MODES = {"base", "deep", "loop", "attack", "card"}
# Parallel model calls inside one idea (verifier batches, both judge orderings,
# the two red teams, divergence mandates, independent base tasks). Parallel
# calls finish sooner but draw the same Pro allowance.
PARALLEL_CALLS = 3
STAGGER_S = 25   # v2: the first agent of each parallel wave starts alone this long, so its cached prefix serves the rest
MAX_INVOCATIONS_PER_TICKER = 400  # hard stop independent of dollars
MAX_ITERATIONS_PER_BRANCH = 30
PATIENCE = 6
N_CANDIDATE_THESES = 12
N_BRANCHES = 3
# v2: one cheap Sonnet + WebSearch pass after ranking checks the top
# N_BRANCHES + PRIOR_ART_EXTRA candidates for published versions of the same
# thesis and demotes them before any branch is funded (research.py _prior_art).
PRIOR_ART_CHECK = True
# v2: before the pairwise judge, each pitch's author answers the red team's
# kill_shot once from its own evidence (research.py writer_rebuttal). Two
# short Sonnet text calls per iteration.
WRITER_REBUTTAL = True
# v2: claims per verifier call (v1: 6). Each call re-sends the fixed CLI
# prefix, so fewer, larger batches cost less; 8 claims x ~4 windows of 2.2k
# characters is ~70k characters of excerpts, well inside one call.
VERIFY_BATCH = 8
PRIOR_ART_EXTRA = 3
TICKER_BUDGET_USD = 400.0
SCREEN_BUDGET_USD_PER_TICKER = 2.00

# ---------------------------------------------------------------------------
# Run profiles. The whole premise is that a wide, high-variance search beats a
# deep polish of one idea, so the default is NOT the maximum: `quick` is sized
# to run several tickers in an evening on a subscription, and only the survivor
# earns a `deep` pass. Select with `research.py --profile`.
#
#   invocations per iteration ~= 6 (agent, verifier, 2 red teams, 2 judges)
# ---------------------------------------------------------------------------
PROFILES = {
    # Data only: the base research load (filings, quarters, consensus,
    # positioning, alt data, competitors, events, debate map) and no thesis.
    # Use it to build a research file on a name you want to think about yourself.
    "notes":    {"base_tasks": None, "mandates": [], "data_only": True,
                 "branches": 0, "iters": 0, "patience": 1, "budget": 40.0},
    # ~25-35 invocations, ~1h: sweep many names. Long and short are both sampled
    # (an unforced pool skewed 13 of 17 ranked ideas short in 2026).
    "quick":    {"base_tasks": ["business_and_kpi_tree", "recent_quarters", "priced_in", "market_structure",
                                "events_and_undigested", "competitors_and_channel", "debate_map"],
                 "mandates": ["open", "long_only", "short_only"],
                 "branches": 1, "iters": 2, "patience": 2, "budget": 60.0},
    # ~75 invocations, ~3-4h: one serious pitch, both sides built.
    "standard": {"base_tasks": None, "mandates": ["open", "long_only", "short_only", "contradict", "alt_data_only"],
                 "branches": 2, "iters": 4, "patience": 3, "budget": 150.0},
    # The survivor: everything, a staged deep-dive phase, successive halving.
    "deep":     {"base_tasks": None, "deep": True, "mandates": None,
                 "branches": 3, "iters": 6, "patience": 4, "budget": 400.0, "halving": {"first": 1, "keep": 2}},
}
DEFAULT_PROFILE = "quick"

# Every tool result stays in the agent's context and is re-read on every later
# turn, so result size multiplies with turn count. 12k chars (~3k tokens) per
# result; long documents are paged with read_source(start) or targeted with
# search_source.
TOOL_RESULT_MAX_CHARS = 12_000
READ_PAGE_MAX_CHARS = 12_000

# Research-call budget per agent invocation, enforced by harness/mcp_server.py.
# `claude -p` ignores max_turns (the flag was never passed), and GTLB's base
# tasks ran 61-71 turns. Counted: every MCP data tool (fetch, read, search,
# run_python...). Not counted: notes, model/pitch writes and the terminal
# tool. From SOFT onward each result carries a "wrap up" warning; past the cap
# data tools refuse and tell the agent to submit, so the terminal payload is
# never lost the way a hard kill loses it. Built-in WebSearch/WebFetch are
# not counted here (they are capped by web_search_uses in the prompt).
TOOL_CALL_BUDGET = {"deep": 55, "base": 30, "diverge": 20, "loop": 30, "attack": 15}
TOOL_CALL_SOFT_MARGIN = 5
NOTE_RESULT_MAX_CHARS = 30_000   # read_note: the agent's own distilled notes, never cut to the raw-source cap
TOOL_CALL_EXEMPT = {"read_note", "write_note", "list_notes", "list_sources", "write_model",
                    "finish_task", "propose_theses", "write_pitch", "submit_attack"}
TERMINAL_TOOL = {"deep": "finish_task", "base": "finish_task", "diverge": "propose_theses", "loop": "write_pitch",
                 "attack": "submit_attack"}
RUN_PYTHON_TIMEOUT_S = 120

# On a Pro/Max subscription the CLI can hit a plan usage limit. When it does,
# sleep and retry rather than losing the run.
USAGE_LIMIT_SLEEP_S = 3600       # fallback wait when the reset time does not parse (e.g. a weekly limit's date)
USAGE_LIMIT_MAX_SLEEP_S = 6 * 3600  # cap when it does ("resets 4:20am")
# A plan limit is never permanent, so the run waits it out rather than failing.
# The 5-hour limit clears in one wait. The WEEKLY limit can be days away, and a
# message like "resets Oct 3, 9am" parses only as a time of day, so each wait is
# at most USAGE_LIMIT_MAX_SLEEP_S and the call re-probes (a refused call costs no
# usage). With 8 waits (<=48h) a weekly limit exhausted the retries, research.py
# failed, and autopitch counted the idea as "no accepted pitch" and moved on, so
# every later experiment failed the same way. A weekly message with a date
# ("resets Oct 3, 9am") does not parse at all and falls back to
# USAGE_LIMIT_SLEEP_S, so 400 waits x >=1h covers 16+ days either way.
USAGE_LIMIT_MAX_WAITS = 400

# A transient capacity or network error ("Overloaded", "Unable to connect") is
# not a plan limit and clears in seconds. These shared one code path until an
# "Overloaded" cost a live run a 15-minute sleep, so they now back off fast.
TRANSIENT_MAX_WAITS = 6
TRANSIENT_MAX_SLEEP_S = 600      # ceiling on the 30s/60s/2m/4m/8m ramp
# Consecutive infrastructure failures (plan limit, timeout, dead MCP) that end a
# phase. These are NOT research signal and must never look like convergence.
MAX_CONSECUTIVE_INFRA_ERRORS = 2

# ---------------------------------------------------------------------------
# Mandate-derived rules (see mandate.py). These names are kept so older code
# paths read one place. Universe: US-listed 10-K filers only (the engine reads
# EDGAR XBRL), so no ADRs / 20-F / 40-F filers.
# ---------------------------------------------------------------------------
COMPETITION = MANDATE.label
HORIZON_MONTHS = MANDATE.horizon_months
MCAP_MIN_USD = MANDATE.mcap_min_usd or 0.0
MCAP_MAX_USD = MANDATE.mcap_max_usd or float("inf")
MAX_INSESSION_GATE_REJECTIONS = 4   # write_pitch hands back failed gates this many times, then lets the pitch through
MEMO_MAX_WORDS = MANDATE.memo_max_words or 10_000
MIN_EXPECTED_RETURN = MANDATE.min_expected_return     # None = no floor
MAX_PRICE_AGE_DAYS = 7            # gate: pitch as_of no older than this
MAX_PRICE_GAP = 0.05              # gate: pitch price within 5% of the live quote at evaluation time
MCAP_SELECT_BUFFER = 1.10 if MANDATE.mcap_min_usd else 1.0   # pick new names a little above the floor
MCAP_CROSSCHECK_MAX_GAP = 0.25    # gate: SEC-shares market cap vs quote-source market cap (catches splits)
# Consensus with fewer analysts than this is labelled "thin", never "Street".
MIN_CONSENSUS_ANALYSTS = 5
# The universe is prefiltered on SEC public float, which lags (last fiscal Q2)
# and excludes insiders, so the band is loose; live market cap decides.
FLOAT_MIN_USD = max(1e8, (MANDATE.mcap_min_usd or 1e8) / 3)
FLOAT_MAX_USD = (MANDATE.mcap_max_usd * 1.5) if MANDATE.mcap_max_usd else float("inf")
# Liquidity floor for the screen: average daily dollar volume.
MIN_ADV_USD = 5e6
EXCHANGES = {"NYSE", "Nasdaq", "NYSE American", "NYSE Arca"}
TMT_SIC = {
    7370, 7371, 7372, 7373, 7374, 7375, 7377, 7379, 7389,
    3570, 3571, 3572, 3575, 3576, 3577, 3578, 3579, 3651, 3652, 3661, 3663, 3669,
    3670, 3672, 3674, 3677, 3678, 3679, 3690, 3695,
    5045, 5065,
    4812, 4813, 4822, 4899,
    2711, 2721, 2731, 2741, 2750, 4832, 4833, 4841, 7310, 7311, 7319,
    7812, 7819, 7822, 7829, 7830, 7841, 7900, 7990, 7996,
    5961,
}
INDUSTRIAL_SIC = {
    1520, 1531, 1540, 1600, 1623, 1700, 1731,                                     # construction
    3410, 3411, 3412, 3420, 3430, 3433, 3440, 3442, 3443, 3444, 3448, 3451, 3452,
    3460, 3470, 3480, 3490,                                                       # fabricated metal
    3510, 3523, 3524, 3530, 3531, 3532, 3533, 3537, 3540, 3541, 3550, 3555, 3559,
    3560, 3561, 3562, 3564, 3567, 3569, 3580, 3585, 3590,                         # machinery
    3600, 3612, 3613, 3620, 3621, 3640,                                           # electrical equipment
    3713, 3714, 3715, 3716, 3720, 3721, 3724, 3728, 3730, 3743, 3760, 3790,       # transport equipment, aerospace
    3812, 3821, 3822, 3823, 3824, 3825, 3826, 3827, 3829, 3861,                   # instruments, defense electronics
    4011, 4013, 4100, 4210, 4213, 4220, 4231, 4400, 4412, 4512, 4513, 4522, 4581,
    4700, 4731,                                                                   # rail, trucking, air, logistics
    5000, 5013, 5030, 5031, 5040, 5050, 5051, 5063, 5064, 5070, 5072, 5080, 5082,
    5084, 5090, 5094, 5099,                                                       # industrial distribution
    7350, 7359, 7361, 7363, 7380, 7381, 7384, 7385,                               # business services, staffing
    8711, 8741, 8742, 8744, 8748,                                                 # engineering, management services
}
CONSUMER_SIC = {
    2000, 2011, 2013, 2015, 2020, 2024, 2030, 2033, 2040, 2050, 2052, 2060, 2070,
    2080, 2082, 2086, 2090, 2092, 2100, 2111,                                     # food, beverage, tobacco
    2200, 2211, 2221, 2250, 2253, 2273, 2300, 2320, 2330, 2340, 2390,             # textiles, apparel
    2510, 2511, 2520, 2531, 2540, 2590, 2840, 2842, 2844,                         # furniture, household, cosmetics
    3021, 3100, 3140, 3630, 3634, 3711, 3751, 3910, 3911, 3942, 3944, 3949, 3990, # footwear, autos, leisure goods
    5110, 5130, 5140, 5141, 5150, 5160, 5180, 5190,                               # consumer wholesale
    5200, 5211, 5271, 5311, 5331, 5399, 5400, 5411, 5412, 5500, 5531, 5600, 5621,
    5651, 5661, 5700, 5712, 5731, 5734, 5735, 5810, 5812, 5900, 5912, 5940, 5944,
    5945, 5960, 5990,                                                             # retail, restaurants
    7011, 7200, 7500, 7510, 7997, 8200,                                           # hotels, personal services, education
}
SIC_SETS = {"tmt": TMT_SIC, "industrial": INDUSTRIAL_SIC, "consumer": CONSUMER_SIC}
# Empty sector list in the mandate = every SIC code (all US 10-K filers).
UNIVERSE_SIC = (set().union(*(SIC_SETS[s] for s in MANDATE.sectors if s in SIC_SETS))
                if MANDATE.sectors else None)

# ---------------------------------------------------------------------------
# Fetching policy.
#
# RESPECT_ROBOTS is off by the project owner's decision: robots.txt is a
# crawler-courtesy convention, and low-volume research reads of public pages
# are not treated as bound by it here.
#
# What is NOT done, at all: defeating a login wall, evading an anti-bot
# challenge (Cloudflare, PerimeterX), or using anyone's credentials. Those
# hosts are out of scope (BLOCKED_HOSTS) and the agent is told to find a public
# alternative instead.
#
# Requests identify themselves honestly by default. A small set of hosts serve
# ordinary public market data but gate it behind a browser-shaped User-Agent
# and a cookie; they are listed explicitly in BROWSER_UA_HOSTS so the exception
# is auditable rather than a blanket disguise.
# ---------------------------------------------------------------------------
RESPECT_ROBOTS = False
USER_AGENT = f"autopitch/0.2 research ({CONTACT})"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BROWSER_UA_HOSTS = {
    "finance.yahoo.com", "query1.finance.yahoo.com", "query2.finance.yahoo.com", "fc.yahoo.com",
    "api.nasdaq.com", "www.nasdaq.com",
    "openinsider.com", "www.boxofficemojo.com",
}
# Login walls / active anti-bot challenges. Not fetched.
BLOCKED_HOSTS = {
    "seekingalpha.com", "www.seekingalpha.com",
    "bloomberg.com", "www.bloomberg.com",
    "capitaliq.com", "www.capitaliq.com", "factset.com", "www.factset.com",
    "tegus.com", "www.tegus.com", "alphasense.com", "www.alphasense.com",
    "glassdoor.com", "www.glassdoor.com", "indeed.com", "www.indeed.com",
    "g2.com", "www.g2.com", "trustpilot.com", "www.trustpilot.com",
    "similarweb.com", "www.similarweb.com", "data.similarweb.com",
    "linkedin.com", "www.linkedin.com",
}
FETCH_TIMEOUT_S = 30
FETCH_MAX_BYTES = 25_000_000
DEFAULT_RATE_PER_S = 3
HOST_RATE_PER_S = {
    "www.sec.gov": 8, "data.sec.gov": 8, "efts.sec.gov": 4,
    "api.gdeltproject.org": 0.18,          # GDELT asks for 1 request / 5s
    "api.elections.kalshi.com": 5,
    "api.github.com": 1.5,
    "pypistats.org": 0.5,
}

# Optional keys (everything degrades gracefully without them)
FINNHUB_API_KEY = os.environ.get("FINNHUB_API_KEY", "")
TIINGO_API_KEY = os.environ.get("TIINGO_API_KEY", "")
FRED_API_KEY = os.environ.get("FRED_API_KEY", "")

USE_GIT = False   # run folders are data, not a code repository

# ---------------------------------------------------------------------------
# Outer loop (rank.py)
# ---------------------------------------------------------------------------
USE_FUNNEL = True             # new tickers come from funnel.py's tournament queue, not random screen batches
AUTOPITCH_PROFILE = os.environ.get("AUTOPITCH_PROFILE", "quick")   # research.py profile for every experiment
# Subscription (cli backend) usage guard. Both are PAUSE levels, not stop
# levels: at or above them every call waits for the window to reset, then the
# run continues on its own (harness/usage.py). The environment variables are
# percents of the plan window; the CLI reports utilization as a 0-1 fraction.
FIVE_HOUR_STOP_AT = float(os.environ.get("AUTOPITCH_FIVE_HOUR_STOP_AT", "95")) / 100
WEEKLY_STOP_AT = float(os.environ.get("AUTOPITCH_WEEKLY_STOP_AT", "90")) / 100
AVOID_OVERAGE = True   # pause while the account is on paid extra usage (real money)
