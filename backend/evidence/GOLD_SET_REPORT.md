# LogicArb 30-Pair Gold-Set Evaluation Report

- **Evaluated At (UTC)**: `2026-12-05T20:40:58.130502+00:00`
- **Dataset**: `30` pairs (`25` live Polymarket temporal pairs + `3` real cross-event `NONE` negatives + `2` directional/rule-trap pairs; pre-labeled for human review in `gold_set_labeled.json`)

## Quantitative Metrics

| Metric | Value |
| :--- | :---: |
| **Precision** | **96.2%** (`TP=25, FP=1`) |
| **Recall** | **100.0%** (`TP=25, FN=0`) |
| **F1 Score** | **98.0%** |
| **Overall Accuracy** | **96.7%** (`29/30`) |
| **Deterministic Temporal Guardrail Catches** | **1** |
| **Resolution-Rule Traps Blocked** | **1/2** |

