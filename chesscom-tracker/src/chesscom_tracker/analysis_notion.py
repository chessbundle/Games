from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import requests

from .analysis_store import AnalysisStore


class NotionAnalysisSyncError(RuntimeError):
    pass


def _rich_text(value: str | None) -> list[dict[str, Any]]:
    if not value:
        return []
    return [
        {"type": "text", "text": {"content": value[index:index + 1900]}}
        for index in range(0, len(value), 1900)
    ][:100]


class NotionAnalysisClient:
    def __init__(self, token: str, data_source_id: str, api_version: str) -> None:
        self.data_source_id = data_source_id
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Notion-Version": api_version,
            "Content-Type": "application/json",
        })

    def create_analysis_page(self, analysis: dict[str, Any], moves: list[dict[str, Any]]) -> str:
        if not analysis.get("game_notion_page_id"):
            raise NotionAnalysisSyncError(
                "The source game has no Notion page ID. Run notion-sync for Chess Games first."
            )
        my_color = str(analysis.get("my_color") or "").title()
        if my_color not in {"White", "Black"}:
            raise NotionAnalysisSyncError(
                "The source game has no valid My Color value; refusing to sync combined-side statistics."
            )
        opponent_color = "Black" if my_color == "White" else "White"
        my_moves = [item for item in moves if item.get("color") == my_color]
        cp_critical = sorted(
            (item for item in my_moves if item.get("cpl") is not None),
            key=lambda item: item["cpl"],
            reverse=True,
        )[:10]
        mate_moves = [
            item for item in my_moves
            if item.get("classification") in {
                "MateEval", "MateBlunder", "MissedMate", "MateDistanceLoss"
            }
        ]
        critical_lines = [
            f"{item['move_number']}{'.' if item['color'] == 'White' else '...'} "
            f"{item['san']} — CPL {item['cpl']} ({item['classification']}); "
            f"engine: {item.get('best_move') or 'N/A'}"
            for item in cp_critical
        ]
        critical_lines.extend(
            f"{item['move_number']}{'.' if item['color'] == 'White' else '...'} "
            f"{item['san']} — {item.get('classification')}; "
            f"best mate {item.get('best_score_mate')}, played mate {item.get('played_score_mate')}; "
            "excluded from CPL"
            for item in mate_moves
        )
        critical_text = "\n".join(critical_lines)

        try:
            result_data = json.loads(analysis.get("result_json") or "{}")
        except json.JSONDecodeError:
            result_data = {}
        opponent = result_data.get("opponent_side", {})
        key_findings = (
            f"BundleChess played {my_color}. "
            f"Analyzed {len(my_moves)} of the game's plies for the account owner's metrics at "
            f"depth {analysis.get('depth')}. CPL calculated for {analysis.get('cpl_moves_analyzed', 0)} "
            f"of the owner's plies; mate evaluations: {analysis.get('mate_eval_count', 0)}, "
            f"mate blunders: {analysis.get('mate_blunder_count', 0)}, "
            f"missed mates: {analysis.get('missed_mate_count', 0)}, "
            f"mate-distance losses: {analysis.get('mate_distance_loss_count', 0)}. "
            f"Owner average CPL: {analysis.get('average_cpl')}; opponent ({opponent_color}) average CPL: "
            f"{opponent.get('average_cpl')}. Owner blunders: {analysis.get('blunder_count', 0)}, "
            f"mistakes: {analysis.get('mistake_count', 0)}, "
            f"inaccuracies: {analysis.get('inaccuracy_count', 0)}; "
            f"score inversions reported: {analysis.get('score_inversion_count', 0)}."
        )
        analyzed_at = analysis.get("completed_at") or datetime.now(timezone.utc).isoformat()
        game_title = (
            f"{analysis.get('white_username') or 'White'} vs "
            f"{analysis.get('black_username') or 'Black'}"
        )
        properties: dict[str, Any] = {
            "Analysis": {"title": _rich_text(
                f"{game_title} · Stockfish depth {analysis.get('depth')} · {analyzed_at[:10]}"
            )},
            "Game": {"relation": [{"id": analysis["game_notion_page_id"]}]},
            "Source": {"select": {"name": "Stockfish"}},
            "Analyzed At": {"date": {"start": analyzed_at}},
            "Engine": {"rich_text": _rich_text(analysis.get("engine"))},
            "Engine Version": {"rich_text": _rich_text(analysis.get("engine_version"))},
            "Depth": {"number": analysis.get("depth")},
            "Nodes": {"number": analysis.get("nodes")},
            "Average CPL": {"number": analysis.get("average_cpl")},
            "Best": {"number": analysis.get("best_count", 0)},
            "Excellent": {"number": analysis.get("excellent_count", 0)},
            "Good": {"number": analysis.get("good_count", 0)},
            "Inaccuracy": {"number": analysis.get("inaccuracy_count", 0)},
            "Mistake": {"number": analysis.get("mistake_count", 0)},
            "Blunder": {"number": analysis.get("blunder_count", 0)},
            "Completeness": {"select": {"name": "Partial"}},
            "Key Findings": {"rich_text": _rich_text(key_findings)},
            "Recommended Focus": {"rich_text": _rich_text(
                "Review BundleChess's highest-CPL moves listed in Critical Moves."
            )},
            "Critical Moves": {"rich_text": _rich_text(critical_text)},
            "Annotated PGN": {"rich_text": _rich_text(analysis.get("annotated_pgn"))},
            "Raw Output": {"rich_text": _rich_text(analysis.get("result_json"))},
            "Limitations": {"rich_text": _rich_text(
                "Average CPL and move-class counts refer to BundleChess's side only; opponent and "
                "combined statistics are retained separately in Raw Output. CPL is calculated only "
                "when symmetric single-root-move candidate searches both return centipawn scores. "
                "Mate blunders, missed mates and mate-distance losses are classified separately and "
                "never converted to CPL. "
                "Tracker CPL thresholds are project-defined, not Chess.com Game Review labels. "
                "Accuracy, Brilliant, Great, and Miss are not calculated. Mainline only."
            )},
        }
        payload = {
            "parent": {"type": "data_source_id", "data_source_id": self.data_source_id},
            "properties": properties,
        }
        for attempt in range(5):
            response = self.session.post(
                "https://api.notion.com/v1/pages", json=payload, timeout=30
            )
            if response.status_code == 429:
                try:
                    delay = int(response.headers.get("Retry-After", "2"))
                except ValueError:
                    delay = 2
                time.sleep(min(max(delay, 1), 60))
                continue
            if response.status_code >= 500 and attempt < 4:
                time.sleep(2 ** attempt)
                continue
            if not response.ok:
                raise NotionAnalysisSyncError(
                    f"Notion API {response.status_code}: {response.text[:1000]}"
                )
            return response.json()["id"]
        raise NotionAnalysisSyncError("Notion API retry limit reached.")


def sync_analysis(db: AnalysisStore, client: NotionAnalysisClient, analysis_id: int) -> str:
    analysis = db.get_analysis_run(analysis_id)
    if not analysis:
        raise NotionAnalysisSyncError(f"Analysis run {analysis_id} does not exist.")
    if analysis.get("status") != "completed":
        raise NotionAnalysisSyncError(
            f"Analysis run {analysis_id} is {analysis.get('status')!r}; only completed runs can be synced."
        )
    if int(analysis.get("summary_version") or 0) < 4 or analysis.get("analysis_method") != "symmetric-root-candidate-v2":
        raise NotionAnalysisSyncError(
            f"Analysis run {analysis_id} uses an outdated CPL calculation method; rerun analysis before syncing."
        )
    if analysis.get("notion_page_id"):
        return str(analysis["notion_page_id"])
    page_id = client.create_analysis_page(analysis, db.get_analysis_moves(analysis_id))
    db.set_analysis_notion_page(analysis_id, page_id)
    return page_id


def sync_pending_analyses(
    db: AnalysisStore, client: NotionAnalysisClient, limit: int = 100
) -> tuple[int, int]:
    rows = db.pending_notion_analyses(limit)
    succeeded = 0
    for row in rows:
        if row is None:
            continue
        sync_analysis(db, client, int(row["analysis_id"]))
        succeeded += 1
    return len(rows), succeeded
