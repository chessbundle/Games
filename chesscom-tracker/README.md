# Chess.com Tracker

A local-first collector for the public games of **BundleChess**. It downloads monthly Chess.com archives through the documented PubAPI, stores raw game data and PGNs in SQLite, exports CSV/JSON/PGN, and can create rows in the existing Notion Chess Games data source.

This is an independent tool and is not affiliated with or endorsed by Chess.com.

## Features

- Full import of every month returned by the public archive endpoint.
- Incremental sync of unseen months and the newest two archive months.
- Raw JSON and PGN preservation; game URL is the deduplication key.
- Sequential requests, descriptive User-Agent, ETag/Last-Modified caching, retry and backoff.
- CSV, JSON and combined PGN export.
- Per-move clock analysis from PGN `[%clk]` and `[%emt]` annotations, with JSON detail and CSV summaries. Daily Chess games are retained in the archive but excluded from this time analysis.
- Stockfish UCI analysis of stored game PGNs, with per-ply evaluation, CPL, best move/PV, mate-event classifications, and annotated PGN. An unrestricted search identifies a candidate best move, then both that candidate and the played move are re-searched from the same root position, depth, and single-root-move restriction. CPL is calculated only when both candidate searches return centipawn scores. Mate blunders, missed forced mates, and mate-distance losses are classified separately and never converted to CPL. BundleChess's own metrics are reported separately from the opponent's and combined game figures. The `analysis-export` command exports detailed per-ply JSON, CSV, and annotated PGN.
- Separate analysis history in SQLite and optional Notion Chess Analyses sync.
- Optional Notion page creation for games not yet synced.

## Requirements and installation (Windows)

Python 3.13 or later.

    py -3.13 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    python -m pip install -e .
    Copy-Item .env.example .env

Check CHESSCOM_USERNAME=bundlechess in .env. The default database is data/chesscom.sqlite3.

## First import

    chesscom-tracker full-sync
    chesscom-tracker status
    chesscom-tracker export
    chesscom-tracker time-report

The initial import may take some time for an account with a long history. Requests are intentionally sequential. Re-running the command is safe: games are keyed by canonical game URL and are updated rather than duplicated.

Routine sync:

    chesscom-tracker sync

This discovers newly available archive months and refreshes the latest two months rather than downloading the full history every time.

## Time management analysis

Run:

    chesscom-tracker time-report

The command reads PGNs already stored in SQLite, excludes games whose time class is Daily, and creates:
- A JSON report with each eligible move's color, SAN, elapsed seconds, remaining seconds, and calculation source.
- A CSV summary with separate White/Black totals, average and median elapsed time, maximum elapsed time, clock coverage, and minimum remaining time.
- A console summary showing how many games were analyzed and how many Daily Chess games were excluded.

Daily Chess games remain in the source archive and regular exports, but are not included in per-move time analysis because their per-move time allowance and available clock data do not support the same meaningful comparison as live games.

PGN `[%emt]` annotations are preferred because they directly state elapsed time. If only `[%clk]` annotations are present, elapsed time is derived from consecutive clock readings for simple Fischer controls such as `600+5`. Multi-period controls are not guessed. Missing timestamps remain missing; the report labels coverage as complete, partial, or unavailable.

## Stockfish game analysis

See [STOCKFISH_ANALYSIS.md](STOCKFISH_ANALYSIS.md) for local engine setup and the full workflow. The analyzer supports standard-chess mainline moves and uses Tracker-defined CPL thresholds, not Chess.com Game Review labels. For each ply, the unrestricted search identifies a best-move candidate. The analyzer then searches both that candidate and the played move from the same pre-move board, depth, and identical single-root-move restriction. CPL is their difference from the mover's perspective. A mate-allowing move is classified as a MateBlunder; missed forced mates, mate-distance losses, ordinary mate evaluations, and search inversions are reported separately. The main CPL and move-classification fields cover BundleChess's side only; opponent and combined figures remain in the analysis JSON.

Single game:

    chesscom-tracker analyze --game-url "https://www.chess.com/game/live/190960390066"

Batch analysis (default: latest 20 eligible games not yet analyzed with the current method):

    chesscom-tracker analyze-batch --limit 20 --depth 12

Preview selection without running the engine:

    chesscom-tracker analyze-batch --all --time-class rapid --rated-only --dry-run

Analyze every eligible stored game, including friendly/unrated and Daily Chess games unless filtered out:

    chesscom-tracker analyze-batch --all --depth 16

Select a date range or time class:

    chesscom-tracker analyze-batch --from-date 2026-01-01 --to-date 2026-12-31 --time-class blitz

By default, an interrupted analysis resumes from its last saved ply, and a later batch run skips games already completed with the current analysis method. Use `--force` to create new runs for completed games or `--no-resume` to start a fresh run instead of resuming an incomplete one.

Inspect and export results:

    chesscom-tracker analysis-list --limit 20
    chesscom-tracker analysis-export --analysis-id 3
    chesscom-tracker analysis-sync

The analysis export creates `exports/analysis-3-details.json`, `exports/analysis-3-moves.csv`, and `exports/analysis-3-annotated.pgn`. The JSON includes the full summary and per-ply engine data; the PGN includes engine comments.

## Optional Notion sync

1. Create a Notion internal integration and copy its secret into .env as NOTION_TOKEN.
2. Share the Chess Games data source with that integration.
3. Set NOTION_CHESS_GAMES_DATA_SOURCE_ID to the Chess Games data-source ID.
4. Run chesscom-tracker notion-sync.

The Notion property names and select options must match the Chess Games schema. The local SQLite database stores the Notion page ID after successful creation. The tool creates new pages only; it does not overwrite existing records. Never commit .env or local SQLite files.

## Commands

- full-sync: re-fetch all monthly archives.
- sync: incremental collection.
- status: local collection counts.
- export: CSV, JSON and PGN.
- notion-sync --limit 100: create up to 100 pending Notion rows.
- time-report: calculate per-move elapsed time and clock summaries from stored non-Daily PGNs.
- analyze --game-url URL: run a new Stockfish analysis for a collected game.
- analysis-export --analysis-id ID: export detailed per-ply JSON, CSV and annotated PGN.
- analyze-batch: run filtered batch analysis across stored games; supports resume and skip-completed behavior.
- analysis-list: list recent analysis runs and their statuses.
- analysis-sync: sync completed current-method Stockfish analyses to Notion.

## Limitations

- Only public games returned by PubAPI are collected.
- Some games may have no PGN or no per-move clock annotations. Time analysis reports coverage and does not invent missing clock data.
- Exact elapsed time is taken from PGN `[%emt]` when present. Otherwise it is derived from successive `[%clk]` values only for simple Fischer controls (`base+increment`). Multi-period controls are not guessed; their clock values are retained but derived elapsed times remain blank.
- The report summarizes each side separately and includes move-level details in JSON. It does not yet write time-analysis records into Notion automatically.
- The API may provide pre-game player ratings but not a reliable post-game rating for every game; unavailable values remain blank.
- The API may expose an accuracy field when Chess.com analysis has been run, but this is not the complete Game Review output.
- This tool does not scrape pages or call undocumented endpoints.
- No scheduler is installed yet. Use Windows Task Scheduler to run the sync command daily after the first full import.

## Suggested Windows Task Scheduler action

Program: the Python executable in .venv\Scripts\python.exe  
Arguments: -m chesscom_tracker.cli sync  
Start in: the chesscom-tracker project folder

## Official references

- PubAPI overview: https://support.chess.com/en/articles/9650547-what-is-the-pubapi-and-how-do-i-use-it
- Monthly PGN API route: https://support.chess.com/en/articles/8705305-how-do-i-get-a-pgn-of-my-game
