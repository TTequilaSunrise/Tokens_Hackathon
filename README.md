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

## Quick Start

### 1. Backend (FastAPI + Z3 + SciPy LP + SSE Stream)
```bash
pip install -r backend/requirements.txt
export GEMINI_API_KEY="your_key"
uvicorn app.main:app --app-dir backend --reload --port 8000
```

### 2. Frontend (React + Vite Dark Quant Terminal + Live SSE Streaming Board)
```bash
npm --prefix frontend install
npm --prefix frontend run dev   # http://localhost:5173 (auto-proxies /api to :8000)
```

## Offline demo (no network, no Gemini key)

Record once, online (about 12 minutes of real Polymarket order books, plus one Gemini pass per cluster):

```bash
python3 backend/record_replay.py --events 8 --minutes 12 --interval 15
```

This writes `backend/replay/clusters.json` (rules, fee schedules, verified edges, verifier verdict) and
`backend/replay/frames.jsonl` (recorded ask ladders). Both are committed. Then run anywhere:

```bash
LOGICARB_OFFLINE=1 uvicorn app.main:app --app-dir backend --port 8000
cd frontend && npm run dev
```

In offline mode `/api/stream` replays the recording in a loop and `/api/scan-live` loads the latest recorded
frames. Only the inputs are recorded: Z3, the per-level LP, the authority gate and the proof certificates are
recomputed on every frame. The board labels every row `RECORDED`, or `CURATED` for the stress scenarios that are
interleaved so the demo also shows act / ask / refuse. Curated rows are not market data. If the network drops
during a live demo, `/api/stream` falls back to the recording by itself.

The interactive sandbox works offline, except "run LLM verifier", which still needs Gemini.

## API Endpoints

- `GET /api/health` — Service health & cache status
- `GET /api/opportunities` — Live + 3 curated proof-carrying demos
- `POST /api/scan-live` — Real-time Polymarket Gamma + L2 CLOB + Gemini + Z3 + LP scan
- `GET /api/stream` — Server-Sent Events (SSE) live streaming Polymarket L2 + hot-path Z3/LP board
- `POST /api/calculator` — Interactive stress-test sandbox (fixed-unit spread vs. LP $t^* \ge 0$ + live red-team verifier)
- `POST /api/approve/{cluster_id}` / `POST /api/reject/{cluster_id}` — Human-in-the-loop authority actions
- `GET /api/ledger` — SHA-256 hash-chained paper trading & circuit-break audit log
- `GET /api/ablation` & `GET /api/gold-eval` — 4-variant ablation & 30-pair gold-set Precision/Recall/F1 reports

## Reproducible Evidence

- [backend/evidence/ABLATION_SUMMARY.md](backend/evidence/ABLATION_SUMMARY.md) — 4-variant controlled ablation table
- [backend/evidence/ablation_report.json](backend/evidence/ablation_report.json) — Structured ablation metrics
- [backend/evidence/forward_snapshots.jsonl](backend/evidence/forward_snapshots.jsonl) — Prospectively timestamped live Polymarket snapshots

## Disclaimer

This repository is an experimental hackathon & research prototype using paper trading only. It does **not** execute real-money transactions and does **not** constitute financial or investment advice. Guaranteed worst-case payoff bounds are mathematically conditional on verified resolution rules and simultaneous leg fills.
