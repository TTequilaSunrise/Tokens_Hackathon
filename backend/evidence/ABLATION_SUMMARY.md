# LogicArb Controlled Ablation & Prospective Forward Evidence

- **Generated At (UTC)**: `2026-12-05T21:46:06.743988+00:00`
- **Benchmark Set**: `11` clusters (`8` real live non-`negRisk` Polymarket clusters + `3` curated stress scenarios)
- **Hot-Path Latency (Data Arrival -> Order Submission)**: avg **`395.2 ms`** (CLOB L2 fetch `385.4 ms` + Z3/LP/Gate **`9.8 ms`**, max `16.3 ms`)
- **Gold-Set Template Exported**: `25` real market pairs in `backend/evidence/gold_set_template.json`

## 4-Variant Ablation Table

| Configuration | False Arb Count ↓ | Fake Profit ($) ↓ | Missed Multi-Hop Opps ↓ | Profit Overestimation ($) ↓ | True Executable Profit ($) ↑ |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **LogicArb (Full System)** | 0 | $0.00 | 0 | +$0.00 | $18.51 |
| **w/o Adversarial Verifier** | 1 | $15.69 | 0 | +$0.00 | $18.51 |
| **w/o Z3 Global Graph (Pairwise-Only)** | 0 | $0.00 | 1 | +$0.00 | $8.91 |
| **Simplified LP (L0-Only, Uncapped, Fee=0)** | 0 | $0.00 | 0 | +$14.08 | $18.51 |

