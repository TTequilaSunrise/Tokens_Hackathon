# LogicArb Controlled Ablation & Prospective Forward Evidence

- **Generated At (UTC)**: `2026-12-05T19:08:36.959683+00:00`
- **Benchmark Set**: `8` clusters (`5` real live non-`negRisk` Polymarket clusters + `3` curated stress-test scenarios)
- **Prospective Forward Log**: `backend/evidence/forward_snapshots.jsonl`

## 4-Variant Ablation Results

| Variant | Hallucinated Edges Kept ↓ | Rule-Trap Blowups ↓ | CLOB Oversize Errors ↓ | Safe Valid Arb Captured ($) ↑ | Decisions (Auto / Human / Reject / NoTrade) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Raw LLM + Naive LP (No Guardrail/Verifier/Cap)** | 1 | 1 | 1 | $17.65 | 3 / 0 / 0 / 5 |
| **w/o Adversarial Verifier** | 0 | 1 | 0 | $19.29 | 2 / 1 / 0 / 5 |
| **w/o CLOB Depth Cap** | 0 | 0 | 1 | $14.94 | 2 / 0 / 1 / 5 |
| **LogicArb (Full Proof-Carrying Agent)** | 0 | 0 | 0 | $19.29 | 1 / 1 / 1 / 5 |

