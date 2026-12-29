from __future__ import annotations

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
        analyzed_at = analysis.get("completed_at") or datetime.now(timezone.utc).isoformat()
        cp_critical = sorted(
            (item for item in moves if item.get("cpl") is not None),
            key=lambda item: item["cpl"],
            reverse=True,
        )[:10]
        mate_moves = [item for item in moves if item.get("classification") == "MateEval"]
        critical_lines = [
            f"{item['move_number']}{'.' if item['color'] == 'White' else '...'} "
            f"{item['san']} — CPL {item['cpl']} ({item['classification']}); "
            f"engine: {item.get('best_move') or 'N/A'}"
            for item in cp_critical
        ]
        critical_lines.extend(
            f"{item['move_number']}{'.' if item['color'] == 'White' else '...'} "
            f"{item['san']} — mate score transition "
            f"(before {item.get('score_before_mate')}, after {item.get('score_after_mate')}); "
            "excluded from CPL"
            for item in mate_moves
        )
        critical_text = "\n".join(critical_lines)
        key_findings = (
            f"Analyzed {analysis.get('moves_analyzed', 0)} plies at depth {analysis.get('depth')}. "
            f"CPL calculated for {analysis.get('cpl_moves_analyzed', 0)} plies; "
            f"mate-score positions excluded: {analysis.get('mate_eval_count', 0)}. "
            f"Average CPL: {analysis.get('average_cpl')}; "
            f"Blunders: {analysis.get('blunder_count', 0)}, "
            f"Mistakes: {analysis.get('mistake_count', 0)}, "
            f"Inaccuracies: {analysis.get('inaccuracy_count', 0)}."
        )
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
                "Review the highest-CPL moves and any mate-score transitions in Critical Moves."
            )},
            "Critical Moves": {"rich_text": _rich_text(critical_text)},
            "Annotated PGN": {"rich_text": _rich_text(analysis.get("annotated_pgn"))},
            "Raw Output": {"rich_text": _rich_text(analysis.get("result_json"))},
            "Limitations": {"rich_text": _rich_text(
                "CPL is calculated only when both evaluations are centipawn scores; mate evaluations "
                "are reported separately. Tracker CPL thresholds are project-defined, not Chess.com "
                "Game Review labels. Accuracy, Brilliant, Great, and Miss are not calculated. Mainline only."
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
