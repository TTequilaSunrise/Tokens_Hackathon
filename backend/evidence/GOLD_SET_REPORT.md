# LogicArb 30-Pair Gold-Set Evaluation Report

- **Evaluated At (UTC)**: `2026-12-05T19:35:31.056560+00:00`
- **Dataset**: `30` pairs (`25` live Polymarket temporal pairs + `3` real cross-event `NONE` negatives + `2` directional/rule-trap pairs; pre-labeled for human review in `gold_set_labeled.json`)

## Quantitative Metrics

| Metric | Value |
| :--- | :---: |
| **Precision** | **100.0%** (`TP=26, FP=0`) |
| **Recall** | **100.0%** (`TP=26, FN=0`) |
| **F1 Score** | **100.0%** |
| **Overall Accuracy** | **100.0%** (`30/30`) |
| **Deterministic Temporal Guardrail Catches** | **1** |
| **Resolution-Rule Traps Blocked** | **1/1** |

