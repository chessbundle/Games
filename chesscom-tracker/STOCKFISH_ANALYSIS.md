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

Accuracy, Brilliant, Great, and Miss are not calculated by this first implementation. Mate-score positions are tracked separately rather than being folded into CPL. Only standard-chess mainline moves are analyzed. Side variations remain in the exported PGN but are not engine-evaluated.
