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

## CPL and mate-event calculation method

For each move, the analyzer first searches the pre-move position without restricting the root move. This search is used only to identify the leading candidate move and its principal variation. The analyzer then re-searches **both** the candidate best move and the move actually played, each from the exact same pre-move position, at the same depth, with the same single-root-move restriction (\`root_moves=[candidate_move]\`). If both moves are identical, their one restricted result is shared.

CPL is calculated from the mover's point of view only when both restricted candidate searches return centipawn scores. The unrestricted probe score is not used as one side of the CPL subtraction. The score of the resulting position is stored separately for the annotated PGN and evaluation history.

Mate scores are never converted to artificial centipawn values. Instead, the analyzer compares the engine's mate result and distance separately:
- \`MateBlunder\`: the played move allows a forced mate against the mover when the best candidate did not.
- \`MissedMate\`: the best candidate forces mate for the mover, but the played move does not preserve it.
- \`MateDistanceLoss\`: both candidates preserve the same forced-mate outcome, but the played move makes the win slower or the loss faster.
- \`MateEval\`: both candidates have the same mate result and distance; no CPL is assigned.
- \`SearchInversion\`: the restricted played-move score is better than the restricted best-candidate score. It is flagged and excluded from CPL pending deeper review.

\`SearchInversion\` is not a mate evaluation. PGN annotations identify it as \`CPL N/A (search inversion)\`, while mate events receive distinct labels and best/played mate distances.

The current method is \`symmetric-root-candidate-v2\` (analysis summary version 4). Previous v1/v2/v3 analysis runs are preserved as \`provisional\`, excluded from the current completion count, batch skip logic and Notion synchronization. They are not deleted. Re-run a game to create a v4 analysis.

## Stored results

SQLite stores each analysis run separately and stores one row per analyzed ply. The move rows include before/after FEN, played SAN, candidate best move, principal variation, root and resulting-position evaluations, CPL, mate scores, depth, nodes, and Tracker classification. Run summaries separately count MateBlunder, MissedMate, MateDistanceLoss, MateEval, and SearchInversion. The run also stores the annotated PGN and summary JSON.

When the original Chess Games page has been synced to Notion, a completed run can be created in the Private Chess Analyses data source and linked to that game. A repeated analysis creates a separate Notion record.

Older completed runs that use the prior different-position or asymmetric candidate scoring are automatically preserved as `provisional` when the summary schema is upgraded. They remain in SQLite but are excluded from Notion sync; run a new analysis to create an account-side summary.

## Initial classification thresholds

These initial labels use project-defined centipawn-loss thresholds and are not Chess.com's proprietary Game Review classifications:

- Best: 0–10 CPL
- Excellent: 11–30 CPL
- Good: 31–60 CPL
- Inaccuracy: 61–100 CPL
- Mistake: 101–200 CPL
- Blunder: 201+ CPL

Accuracy, Brilliant, Great, and Miss are not calculated by this first implementation. CPL thresholds are Tracker-defined rather than Chess.com Game Review labels. Mate-score positions are tracked separately rather than being folded into CPL. Only standard-chess mainline moves are analyzed. Side variations remain in the exported PGN but are not engine-evaluated.
