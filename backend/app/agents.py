"""LLM Discovery Agent & Adversarial Verification Agent (full untruncated rules, temperature=0)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List

import httpx

from .schemas import LogicEdge, MarketInfo, VerificationResult

GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
VALID_RELATIONS = {
    "IMPLIES",
    "EQUIVALENT",
    "MUTUALLY_EXCLUSIVE",
    "COLLECTIVELY_EXHAUSTIVE",
    "COMPLEMENTARY",
}


def _load_dotenv() -> None:
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


async def _call_gemini_json(system_prompt: str, user_prompt: str) -> dict:
    _load_dotenv()
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")

    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.post(GEMINI_OPENAI_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        raw = data["choices"][0]["message"]["content"]
        return json.loads(raw)


async def discover_logical_relations(markets: List[MarketInfo]) -> List[LogicEdge]:
    """
    Discovery Agent: reads COMPLETE market questions, deadlines, and resolution rules
    to extract structured pairwise logical constraints.
    """
    if len(markets) < 2:
        return []

    market_summaries = [
        {
            "id": m.id,
            "question": m.question,
            "end_date": m.end_date,
            "rules_text": m.rules_text,  # Full untruncated text
        }
        for m in markets
    ]

    system_prompt = (
        "You are the Discovery Agent in LogicArb, a Proof-Carrying prediction-market arbitrage system.\n"
        "Extract ONLY strict logical relationships between binary event outcomes (NOT price forecasts).\n"
        "Allowed relation values:\n"
        "- IMPLIES: if `source` resolves YES, `target` MUST resolve YES (e.g., 'IPO by Mar 2027' IMPLIES 'IPO by Jun 2027').\n"
        "- EQUIVALENT: `source` and `target` always resolve identically.\n"
        "- MUTUALLY_EXCLUSIVE: `source` and `target` CANNOT both resolve YES.\n"
        "- COLLECTIVELY_EXHAUSTIVE: at least one must resolve YES.\n"
        "- COMPLEMENTARY: exactly one resolves YES.\n"
        "Only emit relations with confidence >= 0.85. Ignore weak correlations.\n"
        "Return ONLY JSON: {\"edges\": [{\"source\": \"m1\", \"target\": \"m2\", \"relation\": \"IMPLIES\", \"confidence\": 0.98, \"reasoning\": \"...\"}]}"
    )

    user_prompt = (
        "Extract strict logical constraints among these Polymarket contracts:\n"
        + json.dumps(market_summaries, indent=2)
    )

    valid_ids = {m.id for m in markets}
    result = await _call_gemini_json(system_prompt, user_prompt)
    raw_edges = result.get("edges", [])

    edges: List[LogicEdge] = []
    seen = set()
    for item in raw_edges:
        src = item.get("source")
        dst = item.get("target")
        rel = item.get("relation")
        conf = float(item.get("confidence", 0.0))
        if (
            src in valid_ids
            and dst in valid_ids
            and src != dst
            and rel in VALID_RELATIONS
            and conf >= 0.85
            and (src, dst, rel) not in seen
        ):
            seen.add((src, dst, rel))
            edges.append(
                LogicEdge(
                    source=src,
                    target=dst,
                    relation=rel,
                    inferred_by="LLM_DISCOVERY",
                    confidence=round(min(1.0, max(0.0, conf)), 3),
                    reasoning=str(item.get("reasoning", "")),
                )
            )
    return edges


async def verify_resolution_rules_adversarially(
    markets: List[MarketInfo],
    edges: List[LogicEdge],
) -> VerificationResult:
    """
    Adversarial Verification Agent (Red Team): inspects COMPLETE untruncated `rules_text`
    to classify rule compatibility as CLEAR, AMBIGUOUS, or INCOMPATIBLE.
    """
    if not edges:
        return VerificationResult(
            passed=False,
            ambiguity="INCOMPATIBLE",
            resolution_rules_compatible=True,
            counterexample="No strict logical constraints found between these markets.",
            verifier_notes="Discovery Agent found no verifiable logical edges.",
        )

    market_details = [
        {
            "id": m.id,
            "question": m.question,
            "resolution_source": m.resolution_source,
            "end_date": m.end_date,
            "rules_text": m.rules_text,  # Full untruncated text!
        }
        for m in markets
    ]
    proposed_edges = [
        {"source": e.source, "target": e.target, "relation": e.relation, "reasoning": e.reasoning}
        for e in edges
        if e.inferred_by != "Z3_TRANSITIVE"
    ]

    system_prompt = (
        "You are the Adversarial Verification Agent (Red Team Auditor) in LogicArb.\n"
        "Your job is to PROTECT capital by trying to FALSIFY the Discovery Agent's proposed logical relations.\n"
        "Carefully compare the COMPLETE `rules_text`, `resolution_source`, and `end_date` across markets on 4 dimensions:\n"
        "1. Oracle Source (e.g., SEC filing vs news consensus)\n"
        "2. Cutoff Timezone & Exact Deadline (e.g., UTC vs ET, or 'announced by' vs 'completed by')\n"
        "3. Threshold / Definition Drift\n"
        "4. Edge-case Cancellation / Void Clauses\n\n"
        "Classify `ambiguity` as one of:\n"
        "- CLEAR: rules are strictly aligned; no realistic counterexample breaks the logical relation.\n"
        "- AMBIGUOUS: logic likely holds, but minor wording ambiguity or edge-case subjectivity warrants human review.\n"
        "- INCOMPATIBLE: you found a concrete counterexample where the claimed logical relation fails.\n\n"
        "Return ONLY JSON:\n"
        "{\"passed\": true, \"ambiguity\": \"CLEAR\", \"resolution_rules_compatible\": true, "
        "\"counterexample\": null, \"verifier_notes\": \"...\"}"
    )

    user_prompt = json.dumps(
        {"markets": market_details, "proposed_relations": proposed_edges},
        indent=2,
    )

    result = await _call_gemini_json(system_prompt, user_prompt)
    ambiguity = str(result.get("ambiguity", "INCOMPATIBLE")).upper()
    if ambiguity not in ("CLEAR", "AMBIGUOUS", "INCOMPATIBLE"):
        ambiguity = "CLEAR" if result.get("passed") else "INCOMPATIBLE"

    compatible = bool(result.get("resolution_rules_compatible", ambiguity != "INCOMPATIBLE"))
    passed = bool(result.get("passed", ambiguity == "CLEAR")) and compatible and (ambiguity != "INCOMPATIBLE")
    counterexample = result.get("counterexample")
    if isinstance(counterexample, str) and not counterexample.strip():
        counterexample = None

    return VerificationResult(
        passed=passed,
        ambiguity=ambiguity,  # type: ignore[arg-type]
        resolution_rules_compatible=compatible,
        counterexample=counterexample,
        verifier_notes=str(result.get("verifier_notes", "")),
    )
