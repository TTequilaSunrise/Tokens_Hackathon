# LogicArb — A Proof-Carrying Financial Agent for Prediction Markets

> *"Prediction markets price individual events, but often overlook the logical relationships between them. We don't ask AI to predict the future — we ask AI to identify when the market contradicts itself."*
>
> *"We don't trust an agent because it sounds confident. We trust it because every action comes with a verifiable justification."*

## Architecture

```
Polymarket Gamma (Full Rules) + CLOB (Exact L2 Asks)
        │
        ▼
Discovery Agent (Gemini, temp=0) ──► Deterministic Temporal Guardrail (blocks reversed dates)
        │
        ▼
Adversarial Verification Agent (Per-edge CLEAR / AMBIGUOUS / INCOMPATIBLE + Counterexample)
        │
        ▼
Z3 Formal Logic Engine (Consistency Check + Transitive Closure + Feasible World States)
        │
        ▼
Exact Per-Orderbook-Level Linear Program (scipy.optimize.linprog, HiGHS)
        │
        ▼
Graduated Authority Gate (AUTO_EXECUTE / HUMAN_APPROVAL / REJECTED / NO_TRADE)
        │
        ▼
Proof Certificate + SHA-256 Hash-Chained Paper Trading Ledger
```

## Quick Start (Backend)

```bash
pip install -r backend/requirements.txt
cp .env.example .env   # set GEMINI_API_KEY
python3 scripts/check_apis.py
python3 backend/run_e2e_demo.py
python3 backend/run_ablation.py
uvicorn app.main:app --app-dir backend --reload --port 8000
```

## API Endpoints

- `GET /api/health` — Service health & cache status
- `GET /api/opportunities` — Live + 3 curated proof-carrying demos
- `POST /api/scan-live` — Real-time Polymarket Gamma + L2 CLOB + Gemini + Z3 + LP scan
- `POST /api/calculator` — Interactive stress-test sandbox (fixed-unit spread vs. LP $t^* \ge 0$ + optional live red-team verifier)
- `POST /api/approve/{cluster_id}` / `POST /api/reject/{cluster_id}` — Human-in-the-loop authority actions
- `GET /api/ledger` — SHA-256 hash-chained paper trading & circuit-break audit log
- `GET /api/ablation` — 4-variant controlled ablation benchmark report

## Reproducible Evidence

- [backend/evidence/ABLATION_SUMMARY.md](backend/evidence/ABLATION_SUMMARY.md) — 4-variant controlled ablation table
- [backend/evidence/ablation_report.json](backend/evidence/ablation_report.json) — Structured ablation metrics
- [backend/evidence/forward_snapshots.jsonl](backend/evidence/forward_snapshots.jsonl) — Prospectively timestamped live Polymarket snapshots

## Disclaimer

This repository is an experimental hackathon & research prototype using paper trading only. It does **not** execute real-money transactions and does **not** constitute financial or investment advice. Guaranteed worst-case payoff bounds are mathematically conditional on verified resolution rules and simultaneous leg fills.
