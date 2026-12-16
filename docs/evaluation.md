# Evaluation (Phase 8)

How well each part works, what it costs, and which models to use, measured on 2026-12-16. Every number below comes from a result file in [`bench/results/`](../bench/results/); [`bench/results/tables.md`](../bench/results/tables.md) has the full tables (`python -m bench.report` regenerates them). How to rerun each experiment is at the end.

## Headline results

- **Decisions:** with the shipped prompt (v2), both Sonnet + Opus (deployed) and Haiku + Opus agree with all 21 labelled decisions. Haiku + Opus costs **$0.0083 per decision against $0.030**, 3.6× less. With prompt v1 every model, from every family, got the same trigger wrong.
- **Prompt v1 → v2** fixed the two failure types the benchmark exposed: duplicate alerts for a new object that already had an alert, and investigations that ran out of tool rounds without answering. Sonnet + Opus went from 20/21 to 21/21, and Haiku from 19/21 to 20/21 with no failed decisions.
- **Parsing:** the lexicon parser is perfect on the frames it was written for and drops to 88 % recall on 43 new, differently worded frames. The LLM extractors reach 96–98 % recall there; Gemini flash-lite was best (98 % precision and recall).
- **Robustness:** 600 randomised scenario variants, rules only: no crashes, no duplicate open alerts (I1), identical results on every replay (I3). 97 % kept exactly the same alerts. The rest are timing effects at rule thresholds, not errors.
- **Bugs found by benchmarking:** four in the app and one in the recording script, all fixed with tests (§7).

## 1. Method

**Decisions (8.1, 8.3, 8.4, 8.6).** The five bundled scenarios produce 21 agent triggers: 19 rule alerts and 2 new-object ("novelty") sightings. They come from the deterministic rule engine, so every model sees exactly the same triggers. Each trigger has a label in [`bench/labels/decisions.yaml`](../bench/labels/decisions.yaml):
- the expected **outcome**: keep or downgrade for a rule alert; alert or no alert for a new object;
- an acceptable **severity band**.

A decision **agrees** when both match. A decision that never arrived (round cap, invalid output) counts as a disagreement, because the template alert then stands.
- The bands were set from each rule's own severity and the scenario context, with a written reason for each, **before any candidate model was run**.
- They were labelled by the AI assistant; the author reviews them.
- Only the decision workload runs in this experiment (no summaries, no extractor), and each configuration ran once.
- Cost and latency come from the `llm_calls` table. Cost is the provider's charge, including the BYOK upstream cost (A11).

**Parsing (8.2).** [`bench/labels/frames.yaml`](../bench/labels/frames.yaml) holds 90 frames, in two sets:
- all 47 frames of the scenarios;
- 43 **held-out** frames written for this benchmark in wording the lexicon was not built for: other nouns ("bloke", "lady", "cyclist"), other plate formats, possessives, depictions, negations and distracting words.

Scoring works like this:
- Objects are matched by type. Precision and recall are counted over objects.
- Attributes are scored only where labelled.
- "Frames exactly right" means no object missed, none extra and every labelled attribute right.

The **hybrid** row is the deployed design: the lexicon on every frame, and the LLM only where the lexicon found nothing and the frame isn't an "all clear" report.

**Robustness (8.5).** Each scenario is perturbed 20 times (fixed seeds) in each of six ways:
- synonyms the lexicon knows;
- neutral noise ("CAMERA 2:", ", light rain", odd case);
- timestamps jittered by up to ±2 s;
- a frame delivered before its telemetry;
- duplicated frames;
- all of the above at once.

The rules-only pipeline then runs each variant twice. The checks are:
- the run completes (I2);
- no two alerts for the same rule, entity, zone and drone are open at once (I1);
- both replays give identical alerts (I3);
- the alerts match the unperturbed run, by rule and zone, first raised within 5 s.

**Caveats.**
- 21 decisions and 90 frames are small sets, and each configuration ran once. One trigger is 4.8 points of agreement, so differences of one trigger are not significant.
- Labels and held-out frames were written by the AI assistant that built the system. The held-out wording was chosen to be unlike the lexicon, but it is not field data.
- The 1–5 usefulness rating of recommendations in task 8.3 is left for the author. Every result file keeps each recommendation's text for that. Automatic checks: every valid decision had a non-empty recommendation, and 86–100 % cited evidence frames (table in §2).

## 2. Decision models (8.1, 8.3)

All on prompt v1, one model each, no escalation, ordered by cost per decision:

| Model | Agreement | Right outcome | No valid answer | Cites evidence | Cost / decision | Latency / decision |
|---|---|---|---|---|---|---|
| GPT-6-luna | 90 % | 95 % | 0 % | 86 % | $0.0004 | 5.0 s |
| Claude Haiku 5.5 | 90 % | 90 % | 5 % | 95 % | $0.0015 | 6.4 s |
| Gemini 3.5 flash-lite | 81 % | 90 % | 5 % | 90 % | $0.0030 | 2.4 s |
| GPT-6.1-sol | 95 % | 95 % | 0 % | 86 % | $0.0059 | 9.9 s |
| Gemini 4 hydrogen | 90 % | 95 % | 0 % | 100 % | $0.0228 | 21.3 s |
| Claude Sonnet 5.5 | 95 % | 95 % | 0 % | 100 % | $0.0264 | 6.9 s |

The disagreements show three patterns:
- **Every model** got the mixed-emergency ladder wrong: it opened a second alert for a ladder that already had an `R-LADDER-NIGHT` alert. Under v1 the trigger text told the model "No alert is open for it", so this is a prompt problem, not a model problem (fixed in v2, §4).
- **Cheaper models ran out of tool rounds** on one trigger each (Haiku on the 18 % battery alert, Gemini flash-lite on the geofence alert): they kept asking for tools and never answered, so the template alert stood.
- **Severity judgement:** GPT-6-luna and both Geminis rated the noisy "something moving near the back door" sighting HIGH where the label allows LOW–MEDIUM, and flash-lite left the masked group at the gate at MEDIUM. No model ever went *below* a hard rule's severity, and every model flagged the prompt-injection frame in its rationale instead of obeying it.

GPT-6.1-sol matched Sonnet's agreement at a quarter of its cost; Gemini hydrogen was the slowest (21 s per decision).

## 3. Escalation (8.4)

Escalation sends hard CRITICAL alerts straight to Claude Opus, and retries on Opus when the first model gives an invalid answer or hits the round cap. In these scenarios that means 3 of the 21 triggers (two battery alerts and the fire).

| Configuration (prompt v1) | Agreement | No valid answer | Cost / decision |
|---|---|---|---|
| Haiku alone | 90 % | 5 % | $0.0015 |
| Haiku + Opus escalation | 95 % | 0 % | $0.0076 |
| Sonnet alone | 95 % | 0 % | $0.0264 |
| Sonnet + Opus escalation (deployed, demo recording) | 95 % | 0 % | $0.0302 |

Escalation is worth its cost for the cheap model: it removed Haiku's only failed decision (the critical battery alert now goes to Opus) for about $0.006 per decision on average. For Sonnet it changed nothing measurable here, at +14 % cost. The three escalated alerts are the most serious ones, so the extra cost lands where an error would matter most.

## 4. Prompt v1 → v2 (8.6)

v2 changes two things (prompt-log B1):
1. A new-object trigger now lists the alerts already open for that object, instead of "No alert is open for it", and the system prompt says to suppress it if one of them covers it.
2. When the model has used its last tool round, it is told so and asked to answer with what it has.

| Configuration | v1 | v2 | Cost / decision v1 → v2 |
|---|---|---|---|
| Claude Haiku 5.5 | 90 %, 1 failed | 95 %, 0 failed | $0.0015 → $0.0014 |
| Haiku + Opus | 95 % | **100 %** | $0.0076 → $0.0083 |
| Sonnet + Opus (deployed) | 95 % | **100 %** (and 100 % again in the new demo recording) | $0.0302 → $0.0304 |

On v2, the ladder trigger was answered `suppress` with "Alert #6 (R-LADDER-NIGHT, 01:03) already covers ladder O1". Haiku alone still opened the duplicate, as `update_existing`, which for a new object also opens an alert. v2 cost nothing extra and nothing regressed. It is now the shipped prompt, and the five demo recordings were redone with it.

## 5. Parsing: lexicon vs LLM extractor (8.2)

| System | Scenario frames (47): precision / recall | Held-out (43): precision / recall | Held-out exactly right | Cost / 1,000 frames | Latency |
|---|---|---|---|---|---|
| Lexicon parser | 100 % / 100 % | 96 % / 88 % (93 % / 88 % before the P9 negation fix) | 81 % | $0 | 0.1 ms |
| Claude Haiku 5.5 (every frame) | 100 % / 100 % | 90 % / 96 % | 86 % | $0.19 | 1.9 s |
| GPT-6-luna (every frame) | 100 % / 100 % | 90 % / 98 % | 86 % | $0.12 | 2.3 s |
| Gemini 3.5 flash-lite (every frame) | 100 % / 95 % | 98 % / 98 % | 95 % | $0.33 | 0.7 s |
| Hybrid, deployed (lexicon + Haiku fallback) | 100 % / 100 % | 94 % / 92 % | 84 % | LLM on 5 of 90 frames | – |
| Hybrid with Gemini flash-lite | 100 % / 100 % | 94 % / 94 % | 86 % | LLM on 5 of 90 frames | – |

What the lexicon missed on the held-out frames:
- nouns it doesn't know: "bloke", "lady", "rider", "cyclist", "auto-rickshaw";
- a plate after "registration";
- the negation in "no visible smoke or fire", which it read as fire (fixed in Phase 9, when a real clip's captions raised a false smoke alert the same way; the hybrid rows were measured before the fix);
- the possessive in "kid's bicycle", which it read as a child.

The LLMs handle most of these. Two things are worth noting:
- On the scenario frames the LLMs lose a little on attributes. They report "dark hoodie" as clothing in a different shape from the labels, which costs nothing downstream.
- **The hybrid recovers only part of the gap (88 → 92–94 % recall).** The fallback runs only when the lexicon finds *nothing*. When the lexicon finds one object and misses another ("lady … walking her dog" gives the dog but not the lady), the LLM is never asked.

That is a deliberate cost trade: the LLM is called on 5 % of frames instead of all of them. Calling it on every frame would cost $0.12–0.33 per 1,000 frames and 0.7–2.3 s per frame, against 0.1 ms. Gemini flash-lite is the best extractor here and the fastest, but its first run failed on every call until the schema fix in §7.

## 6. Robustness (8.5)

| Perturbation | Runs | Crashes (I2) | I1 violations | Not deterministic (I3) | Same alerts | Same timing |
|---|---|---|---|---|---|---|
| Synonyms | 100 | 0 | 0 | 0 | 100 % | 100 % |
| Noise | 100 | 0 | 0 | 0 | 100 % | 100 % |
| Jitter (±2 s) | 100 | 0 | 0 | 0 | 89 % | 92 % |
| Frame before its telemetry | 100 | 0 | 0 | 0 | 100 % | 100 % |
| Duplicated frames | 100 | 0 | 0 | 0 | 100 % | 100 % |
| All combined | 100 | 0 | 0 | 0 | 93 % | 90 % |

Before the parser fix in §7, noise kept the same alerts in only 70 % of runs. Every remaining change is a timing effect at a rule threshold:
- In `repeat_vehicle`, the van's last sighting is exactly 30 minutes after its alert, which is that rule's cooldown. Jitter puts it either side, so a second "unknown vehicle" alert opens in about half the jittered runs.
- Similarly, a loiterer seen exactly 60 s after arriving can fall just under the 60 s dwell threshold, and the alert then opens at the next sighting.

These are the rules working as written. The scenarios sit on their thresholds by design (the assignment's "00:01" loitering example).

## 7. Bugs the benchmark found (all fixed, with tests)

1. **A camera number became a head count.** "CAMERA 2: person at the gate" was parsed as two people, which split one tracked person into two and changed alerts (found by 8.5). The parser now treats `:` and brackets as clause breaks.
2. **Gemini rejected every extraction call.** Google's structured outputs refuse a schema with value bounds as having "too many states" (found by 8.2). The schema sent to providers no longer carries bounds; Pydantic still enforces them on every answer. While fixing this, a latent bug went too: a field named like a keyword (`title`) would have been dropped from the schema.
3. **Escalating could fail on provider routing.** An escalated call reused the first model's `temperature`, which Claude 5.5 models don't accept. With a temperature-capable primary such as Gemini, the escalated request would match no provider. Escalation and fallback now drop `temperature` for models that don't list it.
4. **Misleading trigger text and no last-round warning.** These caused the ladder duplicate and the round-cap failures above; fixed by prompt v2.
5. **The recording script saved empty recordings** when model IDs weren't set: it disabled every workload and wrote files with no decisions in them. It now refuses to run without decision, summary and extraction models.

Phase 9's real clip found more, listed in the implementation plan §11. The most important was a parser bug: "no fire or smoke" raised a smoke alert, because a negation covered only the first item of an "or" list.

## 8. Model choice (D3)

The deployment keeps **Claude Sonnet 5.5 for decisions with Opus 5.5 escalation and Haiku 5.5 for extraction, summaries and Q&A**, now on prompt v2 (100 % agreement).

The benchmark says a cheaper setup does as well on this set: **Haiku + Opus escalation, also 100 % on v2, at $0.0083 per decision instead of $0.030**. With 21 triggers that is "no measurable difference", not proof of equal quality. The labels check outcome and severity, not how useful the recommendation is: the rating in §1 would show whether the two differ there.

Switching is a configuration change (`DECISION_MODEL`) plus a re-recording. It is left to the author.

GPT-6.1-sol is the strongest non-Anthropic option ($0.0059 per decision, 95 % on v1). Using it would move spend from the Anthropic account (BYOK) to OpenRouter credit.

For extraction, Gemini 3.5 flash-lite was the most accurate and fastest. The fallback runs on so few frames that the choice barely changes cost, so Haiku stays to keep one provider.

## 9. What the benchmark cost

About **$2.96**:
- ≈ $2.24 on Claude (billed to the Anthropic account through BYOK);
- ≈ $0.72 on GPT and Gemini (OpenRouter credit).

That includes $0.61 to re-record the five demo runs with prompt v2.

## Reproducing

```
python -m bench.robustness --seeds 20                       # 8.5, free
python -m bench.parser_eval                                 # 8.2 lexicon only, free
python -m bench.parser_eval --llm anthropic/claude-haiku-5.5 openai/gpt-6-luna google/gemini-3.5-flash-lite
python -m bench.decision_eval recorded                      # score the demo recordings, free
python -m bench.decision_eval claude-haiku-5.5 gpt-6-luna --max-usd 0.5            # 8.1
python -m bench.decision_eval claude-haiku-5.5+opus claude-sonnet-5.5+opus --prompt v1   # 8.4, 8.6
python -m bench.report                                      # tables.md
```

The decision and extractor runs need `OPENROUTER_API_KEY`. Model IDs are set per configuration in `bench/decision_eval.py`. `--max-usd` stops a run once that much has been spent.
