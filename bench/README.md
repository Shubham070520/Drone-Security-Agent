# bench

Phase 8 benchmarks. Results and method: [docs/evaluation.md](../docs/evaluation.md).

| Module | Experiment | Cost |
|---|---|---|
| `robustness.py` | 8.5: randomised scenario variants, invariants I1–I3, rules only | free |
| `parser_eval.py` | 8.2: lexicon parser vs LLM extractors on `labels/frames.yaml` | free for the lexicon; cents per model |
| `decision_eval.py` | 8.1/8.3/8.4/8.6: decision models, escalation and prompt versions on `labels/decisions.yaml` | $0.01–0.65 per configuration; `--max-usd` caps it |
| `report.py` | renders every result file into `results/tables.md` | free |
| `common.py` | label loading and scoring (pure, unit-tested in `tests/bench/`) | – |

Run them as modules from the repository root, e.g. `python -m bench.robustness`.
