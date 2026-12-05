# LogicArb Controlled Ablation & Prospective Forward Evidence

- **Generated At (UTC)**: `2026-12-05T19:33:33.050136+00:00`
- **Benchmark Set**: `11` clusters (`8` real live non-`negRisk` Polymarket clusters + `3` curated stress scenarios)
- **Hot-Path Latency (Data Arrival -> Order Submission)**: avg **`411.1 ms`** (CLOB L2 fetch `402.9 ms` + Z3/LP/Gate **`8.2 ms`**, max `12.6 ms`)
- **Gold-Set Template Exported**: `25` real market pairs in `backend/evidence/gold_set_template.json`

## 4-Variant Ablation Table

| Configuration | False Arb Count ↓ | Fake Profit ($) ↓ | Missed Multi-Hop Opps ↓ | Profit Overestimation ($) ↓ | True Executable Profit ($) ↑ |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **LogicArb (Full System)** | 0 | $0.00 | 0 | +$0.00 | $19.29 |
| **w/o Adversarial Verifier** | 1 | $16.28 | 0 | +$0.00 | $19.29 |
| **w/o Z3 Global Graph (Pairwise-Only)** | 0 | $0.00 | 1 | +$0.00 | $9.61 |
| **Simplified LP (L0-Only, Uncapped, Fee=0)** | 0 | $0.00 | 0 | +$13.30 | $19.29 |

