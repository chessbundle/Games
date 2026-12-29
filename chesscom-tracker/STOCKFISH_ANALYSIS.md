# Stockfish Analysis

## Local configuration (Windows)

Install Stockfish separately. Do not copy the engine executable into this repository.

Add these values to the existing local .env file:

    STOCKFISH_PATH=C:\path\to\stockfish-windows-x86-64.exe
    STOCKFISH_DEPTH=16
    STOCKFISH_THREADS=1
    STOCKFISH_HASH_MB=256
    NOTION_CHESS_ANALYSES_DATA_SOURCE_ID=<your-private-analyses-data-source-id>

Keep workspace-specific Notion data-source IDs and the real integration token in the local .env file. Do not commit them to a public repository.

## Install updated Tracker code

From the chesscom-tracker directory, update the feature branch and reinstall the editable package:

    git fetch origin
    git checkout feat/stockfish-game-analysis
    git pull
    python -m pip install -e .

## Analyze one stored game

    chesscom-tracker analyze --game-url "https://www.chess.com/game/live/190960390066"

The game must already exist in the local SQLite database. The analysis command reads its PGN and creates a new analysis run. It does not modify the source game or overwrite earlier analysis runs.

To increase search depth:

    chesscom-tracker analyze --game-url "https://www.chess.com/game/live/190960390066" --depth 20

To save locally without attempting Notion sync:

    chesscom-tracker analyze --game-url "https://www.chess.com/game/live/190960390066" --no-notion

If Notion sync was not configured during analysis, retry later:

    chesscom-tracker analysis-export --analysis-id 3
chesscom-tracker analysis-sync

`analysis-export` creates three files in `exports/`: a full JSON document with the summary and every ply's position, evaluation, CPL, best move and PV; a CSV move table; and the annotated PGN.

## Generalized batch analysis

The same analyzer can process one game or a filtered set of games. The batch command defaults to 20 eligible games that have not yet been completed with the current analysis method:

    chesscom-tracker analyze-batch --limit 20 --depth 12

Preview a selection without running Stockfish:

    chesscom-tracker analyze-batch --all --time-class rapid --rated-only --dry-run

Analyze all stored games with PGNs, including Daily and unrated/friendly games unless you explicitly filter them out:

    chesscom-tracker analyze-batch --all --depth 16

Filter by UTC date and time class:

    chesscom-tracker analyze-batch --from-date 2026-01-01 --to-date 2026-12-31 --time-class blitz

Available time classes are Bullet, Blitz, Rapid, and Daily. --rated-only is optional; by default unrated friendly games are also eligible for engine analysis. Daily Chess is excluded from time-management reports, but not automatically excluded from chess-position analysis.

Interrupted games are resumable from the last saved ply. A later batch run skips games already completed with the current method and continues unfinished/failed runs where possible. Use --force to create a new run for already completed games, or --no-resume to start a fresh run instead of resuming an incomplete one.

Inspect analysis history and export per-move detail:

    chesscom-tracker analysis-list --limit 20
    chesscom-tracker analysis-export --analysis-id 3

The batch command also creates a consolidated CSV in exports/ with one summary row per completed game.

## CPL calculation method

For each move, the analyzer first searches the position without restricting the root move to obtain the engine's best move and score. It then searches the same pre-move position, at the same depth, with the actual played move as the only allowed root move (python-chess root_moves=[played_move]). The two scores are compared from the mover's point of view. This is the basis for CPL.

The score of the resulting position is kept separately for the annotated PGN and evaluation history; it is not subtracted from the pre-move score to calculate CPL. If the actual move is the engine's best move, the first search result is reused. Mate scores are reported separately and are not turned into artificial centipawn values. If restricted and unrestricted searches unexpectedly invert their scores, the move receives zero CPL and the inversion is recorded for quality review.

The main run-level CPL and move classifications cover BundleChess's own side. Opponent and combined figures are retained separately. The current method is recorded as same-position-root-move-v1 (analysis summary version 3). Earlier completed versions that used different-position CPL are preserved as provisional and excluded from the current completion count and Notion synchronization; they are not deleted.

## Stored results

SQLite stores each analysis run separately and stores one row per analyzed ply. The move rows include before/after FEN, played SAN, engine best move, principal variation, evaluation, centipawn loss, depth, nodes, and Tracker classification. The run also stores the annotated PGN and summary JSON.

When the original Chess Games page has been synced to Notion, a completed run can be created in the Private Chess Analyses data source and linked to that game. A repeated analysis creates a separate Notion record.

Older completed runs that contain combined-side totals are automatically preserved as `provisional` when the summary schema is upgraded. They remain in SQLite but are excluded from Notion sync; run a new analysis to create an account-side summary.

## Initial classification thresholds

These initial labels use project-defined centipawn-loss thresholds and are not Chess.com's proprietary Game Review classifications:

- Best: 0–10 CPL
- Excellent: 11–30 CPL
- Good: 31–60 CPL
- Inaccuracy: 61–100 CPL
- Mistake: 101–200 CPL
- Blunder: 201+ CPL

Accuracy, Brilliant, Great, and Miss are not calculated by this first implementation. CPL thresholds are Tracker-defined rather than Chess.com Game Review labels. Mate-score positions are tracked separately rather than being folded into CPL. Only standard-chess mainline moves are analyzed. Side variations remain in the exported PGN but are not engine-evaluated.
