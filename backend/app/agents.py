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


CACHE_PATH = Path(__file__).resolve().parents[1] / "cache" / "llm_cache.json"


def _read_llm_cache() -> dict:
    if not CACHE_PATH.exists():
        return {}
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_llm_cache(cache: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    except Exception:
        pass


async def _call_gemini_json(system_prompt: str, user_prompt: str, use_cache: bool = True) -> dict:
    import asyncio
    import hashlib

    _load_dotenv()
    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

    cache_key = hashlib.sha256(
        json.dumps({"model": model, "sys": system_prompt, "usr": user_prompt}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if use_cache:
        cache = _read_llm_cache()
        if cache_key in cache:
            return cache[cache_key]

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")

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

    last_exc: Exception | None = None
    async with httpx.AsyncClient(timeout=30.0) as client:
        for attempt in range(4):
            try:
                resp = await client.post(GEMINI_OPENAI_URL, headers=headers, json=payload)
                if resp.status_code == 429 and attempt < 3:
                    await asyncio.sleep(5.0 * (attempt + 1))
                    continue
                if resp.status_code in (500, 502, 503, 504) and attempt < 3:
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                raw = data["choices"][0]["message"]["content"]
                parsed = json.loads(raw)
                if use_cache:
                    cache = _read_llm_cache()
                    cache[cache_key] = parsed
                    _write_llm_cache(cache)
                return parsed
            except Exception as exc:
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(3.0 * (attempt + 1))
                else:
                    raise last_exc
    raise RuntimeError(f"Gemini request failed: {last_exc}")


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
) -> tuple[VerificationResult, List[LogicEdge]]:
    """
    Per-edge Adversarial Verification Agent (Red Team): inspects COMPLETE untruncated
    `rules_text` and evaluates EACH edge individually.
      - Only marks an edge INCOMPATIBLE (deleted) if a concrete counterexample world state exists.
      - Wording/oracle differences without strict logical failure downgrade to AMBIGUOUS (human review)
        while preserving valid edges in the cluster.
    Returns: (VerificationResult, updated_edges)
    """
    active_edges = [e for e in edges if not e.rejected and e.inferred_by != "Z3_TRANSITIVE"]
    already_rejected = [e for e in edges if e.rejected]

    if not active_edges:
        return (
            VerificationResult(
                passed=False,
                ambiguity="INCOMPATIBLE",
                resolution_rules_compatible=True,
                counterexample="No valid logical constraints remain after deterministic filtering.",
                verifier_notes="No verifiable edges left to audit.",
            ),
            edges,
        )

    market_details = [
        {
            "id": m.id,
            "question": m.question,
            "resolution_source": m.resolution_source,
            "end_date": m.end_date,
            "rules_text": m.rules_text,  # Full untruncated text
        }
        for m in markets
    ]
    proposed_edges = [
        {"idx": i, "source": e.source, "target": e.target, "relation": e.relation, "reasoning": e.reasoning}
        for i, e in enumerate(active_edges)
    ]

    system_prompt = (
        "You are the Adversarial Verification Agent (Red Team Auditor) in LogicArb.\n"
        "Audit EACH proposed logical edge individually against the COMPLETE `rules_text`, `resolution_source`, and `end_date`.\n"
        "For each edge (by `idx`), assign `verdict`:\n"
        "- CLEAR: rules align cleanly and the logical relation strictly holds.\n"
        "- AMBIGUOUS: logic likely holds, but minor wording/oracle phrasing differences exist (flag for human review; do NOT delete edge).\n"
        "- INCOMPATIBLE: you can construct a concrete, realistic world-state counterexample (e.g. {\"m1\": true, \"m2\": false}) "
        "where the relation strictly fails due to conflicting definitions/scope (DELETE ONLY this edge).\n\n"
        "Return ONLY JSON:\n"
        "{\n"
        "  \"edge_verdicts\": [\n"
        "    {\"idx\": 0, \"verdict\": \"CLEAR\", \"counterexample\": null, \"counterexample_state\": null, \"reason\": \"...\"}\n"
        "  ],\n"
        "  \"summary_notes\": \"...\"\n"
        "}"
    )

    user_prompt = json.dumps(
        {"markets": market_details, "proposed_edges": proposed_edges},
        indent=2,
    )

    result = await _call_gemini_json(system_prompt, user_prompt)
    verdicts_by_idx = {int(v["idx"]): v for v in result.get("edge_verdicts", []) if "idx" in v}

    updated_edges: List[LogicEdge] = []
    any_ambiguous = False
    any_incompatible = False
    first_counterexample = None
    first_ce_state = None
    kept_count = 0

    for i, e in enumerate(active_edges):
        v = verdicts_by_idx.get(i, {"verdict": "CLEAR"})
        verdict = str(v.get("verdict", "CLEAR")).upper()
        if verdict == "INCOMPATIBLE":
            any_incompatible = True
            ce = v.get("counterexample") or v.get("reason") or f"Edge {e.source} -> {e.target} failed verification."
            if not first_counterexample:
                first_counterexample = str(ce)
                ce_st = v.get("counterexample_state")
                if isinstance(ce_st, dict):
                    first_ce_state = {str(k): bool(val) for k, val in ce_st.items()}
            updated_edges.append(
                e.model_copy(update={"rejected": True, "reasoning": f"[VERIFIER DELETED] {ce}"})
            )
        else:
            if verdict == "AMBIGUOUS":
                any_ambiguous = True
            kept_count += 1
            updated_edges.append(e)

    updated_edges.extend(already_rejected)

    if kept_count == 0 and any_incompatible:
        overall_ambiguity = "INCOMPATIBLE"
        passed = False
        compatible = False
    elif any_ambiguous or any_incompatible:
        overall_ambiguity = "AMBIGUOUS"
        passed = True
        compatible = True
    else:
        overall_ambiguity = "CLEAR"
        passed = True
        compatible = True

    return (
        VerificationResult(
            passed=passed,
            ambiguity=overall_ambiguity,  # type: ignore[arg-type]
            resolution_rules_compatible=compatible,
            counterexample=first_counterexample,
            counterexample_state=first_ce_state,
            verifier_notes=str(result.get("summary_notes", "")),
        ),
        updated_edges,
    )
