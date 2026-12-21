"""Offline knowledge-base indexer: exact DTC lookup + SQLite FTS5 primary retrieval.

Uses zero heavyweight embedding models and preserves attribution/verification status.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from src.storage.db import Database


class RAGIndexer:
    """Indexes starter DTC table and offline troubleshooting notes into SQLite FTS5."""

    def __init__(
        self,
        db: Database,
        dtc_db_path: str | Path | None = None,
        manuals_dir: str | Path | None = None,
    ) -> None:
        self.db = db
        if dtc_db_path is None:
            p_new = Path("data/kb/dtc_starter.json")
            p_old = Path("data/dtc_database.json")
            self.dtc_db_path = p_new if p_new.exists() else p_old
        else:
            self.dtc_db_path = Path(dtc_db_path)

        if manuals_dir is None:
            m_new = Path("data/kb")
            m_old = Path("data/manuals")
            self.manuals_dir = m_new if m_new.exists() else m_old
        else:
            self.manuals_dir = Path(manuals_dir)

        self._dtc_map: dict[str, dict[str, Any]] = {}
        self.load_dtc_map()

    def load_dtc_map(self) -> dict[str, dict[str, Any]]:
        if not self.dtc_db_path.exists():
            self._dtc_map = {}
            return self._dtc_map
        entries = json.loads(self.dtc_db_path.read_text(encoding="utf-8"))
        self._dtc_map = {str(item["code"]).upper(): item for item in entries}
        return self._dtc_map

    def lookup_dtc(self, code: str) -> dict[str, Any] | None:
        """Exact code match against the local DTC table (never model memory)."""
        return self._dtc_map.get(code.upper().strip())

    def all_dtcs(self) -> list[dict[str, Any]]:
        return list(self._dtc_map.values())

    @staticmethod
    def chunk_text(text: str, max_chars: int = 500, overlap: int = 80) -> list[str]:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        chunks: list[str] = []
        current = ""
        for para in paragraphs:
            if len(current) + len(para) + 2 <= max_chars:
                current = f"{current}\n\n{para}".strip()
            else:
                if current:
                    chunks.append(current)
                if len(para) <= max_chars:
                    current = para
                else:
                    start = 0
                    while start < len(para):
                        end = min(len(para), start + max_chars)
                        chunks.append(para[start:end])
                        if end == len(para):
                            break
                        start = max(0, end - overlap)
                    current = ""
        if current:
            chunks.append(current)
        return chunks

    def build_index(self, force_rebuild: bool = False) -> int:
        if self.db.count_kb_documents() > 0 and not force_rebuild:
            return self.db.count_kb_documents()

        if force_rebuild:
            self.db.clear_kb()

        inserted = 0
        for code, entry in self._dtc_map.items():
            text = (
                f"DTC {code}: {entry.get('meaning', '')}\n"
                f"Domain: {entry.get('domain', '')} | Severity: {entry.get('severity', '')}\n"
                f"Verification: {entry.get('verification_status', 'UNVERIFIED')}\n"
                f"Related PIDs: {', '.join(entry.get('related_pids', []))}\n"
                f"Symptoms: {'; '.join(entry.get('symptoms', []))}\n"
                f"Possible Causes: {'; '.join(entry.get('possible_causes', []))}\n"
                f"Repair Steps: {'; '.join(entry.get('repair_steps', []))}"
            )
            self.db.insert_kb_document(
                source=self.dtc_db_path.name,
                title=f"{code} - {entry.get('meaning', '')}",
                content=text,
                domain=entry.get("domain"),
                code=code,
                metadata=entry,
            )
            inserted += 1

        if self.manuals_dir.exists():
            for path in sorted(self.manuals_dir.glob("*")):
                if path.suffix.lower() not in {".txt", ".md"}:
                    continue
                raw = path.read_text(encoding="utf-8", errors="ignore")
                for idx, chunk in enumerate(self.chunk_text(raw)):
                    self.db.insert_kb_document(
                        source=path.name,
                        title=f"{path.stem} (section {idx + 1})",
                        content=chunk,
                        domain=self._infer_domain(chunk),
                        code=None,
                        metadata={"file": path.name, "chunk": idx, "verification_status": "UNVERIFIED_STARTER_NOTE"},
                    )
                    inserted += 1

        return inserted

    @staticmethod
    def _infer_domain(text: str) -> str:
        low = text.lower()
        if any(k in low for k in ("voltage", "battery", "alternator", "vpwr", "can bus")):
            return "Electrical"
        if any(k in low for k in ("coolant", "ect", "thermostat", "maf", "engine")):
            return "Engine"
        if any(k in low for k in ("fuel", "trim", "injector", "frp", "transmission", "throttle")):
            return "Powertrain"
        if any(k in low for k in ("brake", "abs", "steering", "suspension")):
            return "Chassis"
        if any(k in low for k in ("hvac", "a/c", "blower", "cabin")):
            return "HVAC"
        return "Body"

    def search(self, query: str, top_k: int = 4) -> list[dict[str, Any]]:
        if self.db.count_kb_documents() == 0:
            self.build_index()
        return self.db.search_kb_fts(query, top_k=top_k)
