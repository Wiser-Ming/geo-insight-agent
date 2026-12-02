from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from geo_insight.casework.acceptance import SamplingProtocol, _time


def _answer_fingerprint(text: str) -> str:
    checked = 2166136261
    raw = text.encode("utf-16-le")
    for position in range(0, len(raw), 2):
        unit = int.from_bytes(raw[position:position + 2], "little")
        checked = ((checked ^ unit) * 16777619) & 0xFFFFFFFF
    return format(checked, "x")


def materialize_capture(protocol: SamplingProtocol, inbox: Path, output: Path) -> tuple[str, ...]:
    if inbox.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Capture inbox exceeds size limit")
    rows = json.loads(inbox.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list) or not 0 < len(rows) <= len(protocol.slots):
        raise ValueError("Unexpected number of sampling slots")
    payloads = {}
    ids = []
    sessions = set()
    last_slot = 0
    last_time = _time(protocol.conditions.window_start)
    for row in rows:
        slot = row["idx"]
        if type(slot) is not int or not last_slot < slot <= len(protocol.slots):
            raise ValueError("Sampling slots must match the frozen sequence")
        last_slot = slot
        round_no, question = protocol.slots[slot - 1]
        if row["question"] != question.prompt or row["question_id"] != question.question_id:
            raise ValueError("Capture question differs from the frozen prompt")
        sent = _time(row["submitted_at"])
        captured = _time(row["captured_at"])
        if not last_time <= sent <= captured < _time(protocol.conditions.window_end):
            raise ValueError("Capture lies outside the frozen sequence or window")
        last_time = sent
        session = row["private_conversation_url"]
        if not re.fullmatch(r"https://www\.doubao\.com/chat/\d+", session) or session in sessions:
            raise ValueError("Capture session is not an independent consumer session")
        sessions.add(session)
        if row["mode"] != protocol.mode or row["search_setting"] != protocol.search_setting:
            raise ValueError("Capture settings differ from frozen protocol")
        answer = row["answer"]
        if not answer.strip() or _answer_fingerprint(answer) != row["answerFingerprint"]:
            raise ValueError("Copied answer failed its clipboard integrity check")
        stamp = datetime.fromisoformat(protocol.conditions.window_start).strftime("%Y%m%d")
        key = f"DB-{stamp}-R{round_no}-{question.question_id}"
        inline = row["marks"]
        panel = row["panel"]
        if row["paneState"] == "unresolved":
            citation_state = "unknown"
        elif row["paneState"] == "observed":
            citation_state = "panel_and_inline_observed" if inline else "panel_only_observed"
        else:
            citation_state = "inline_observed" if inline else "not_displayed"
        observation = {
            "observation_id": key, "source": "豆包消费者端", "source_type": "consumer_web",
            "collection_method": "assisted_official_web_ui",
            "private_conversation_url": session, "submitted_at": row["submitted_at"],
            "captured_at": row["captured_at"], "timezone": protocol.conditions.timezone,
            "exact_prompt": question.prompt, "displayed_mode": row["mode"],
            "observation_status": "complete", "web_search_status": row["search_status"],
            "visible_citation_state": citation_state,
            "reference_evidence_file": key + ".references.json",
            "answer_markdown": answer, "answer_sha256_utf8": sha256(answer.encode()).hexdigest(),
            "sampling": {
                "protocol_id": protocol.protocol_id, "protocol_digest": protocol.digest,
                "round": round_no, "slot": slot, "account_alias": protocol.account_alias,
                "visible_model": row["visible_model"], "search_setting": row["search_setting"],
                "search_status": row["search_status"], "personalization": protocol.personalization,
                "retry_reason": row.get("retry_reason"), "capture_wait_note": row.get("capture_wait_note"),
            },
        }
        supplement = {
            "observation_id": key, "evidence_revision": 1, "visible_citation_state": citation_state,
            "web_search_status": row["search_status"], "ui_summary": row["summary"],
            "observed_at": row["captured_at"], "panel_references": panel,
            "inline_markers": inline, "search_keywords": row["keywords"],
            "analysis_scope": "local_reference_only", "entry_pages_opened": False,
        }
        for name, data in ((key + ".json", observation), (key + ".references.json", supplement)):
            payloads[name] = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        ids.append(key)
    output.mkdir(parents=True, exist_ok=True)
    for name, payload in payloads.items():
        target = output / name
        if target.exists() and target.read_text(encoding="utf-8") != payload:
            raise ValueError("Existing immutable capture differs")
    for name, payload in payloads.items():
        target = output / name
        if not target.exists():
            with target.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
    return tuple(ids)
