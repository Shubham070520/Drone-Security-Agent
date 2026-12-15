# Problem Statement — Drone Security Analyst Agent

> Source: *FlytBase Hiring Assignment: Agentic AI Engineer* (`FlytBase Agentic AI Assignment (1).pdf`).
> This document restates the assignment and adds our interpretation, so anyone (human or AI agent) working on this repo has the full context without opening the PDF.

## How to read this document

Every requirement-like statement is tagged by **where it comes from**:

| Tag | Meaning |
|---|---|
| **[REQ]** | **Mandatory**: stated as a must in the assignment ("The system should…", "What we expect you to produce", "What to submit"). |
| **[EVAL]** | **Not in the build list, but named in the evaluation criteria**. Not strictly mandatory, but the score depends on it, so we treat it as required. |
| **[OPT]** | **Optional enhancement** that the assignment names itself ("Brownie points", report suggestions). |
| **[ASSUME]** | **Our engineering assumption or design decision**. Not in the assignment. Can be changed; each one should be justified in the report. |

Sections 1–6 contain only what the PDF says (tagged REQ / EVAL / OPT). Sections 7–9 are our interpretation and design intent (mostly ASSUME).

---

## 1. Context

### 1.1 Who is asking and why

**FlytBase** builds software around drones, live video and telemetry. Much of their work is making **agents reason well over that kind of data**. This assignment is a hiring exercise for the **Agentic AI Engineer** role.

What they say they are testing:

- Building a prototype with AI is now fast. What sets engineers apart is **how they direct that work**:
  - how they **break a problem into pieces**,
  - how they **guide AI tools** through it,
  - how well they **understand what came out**,
  - and how they **show that it works**.
- **"We are evaluating you, not the AI's output."** Any agent or tool is allowed (Claude Code, Codex, Cursor, …). AI tools are expected to be used **at every stage**.
- They want to see **how we work**, to judge how well we would fit with their team.

### 1.2 Logistics

| Item | Detail |
|---|---|
| Time window | **2 days** from receipt of the assignment |
| Submit to | Assignment portal (link in the email) |
| Questions | hello@flytbase.com |
| Code review | **They do not review code.** No repo needs to be shared. |
| Environment | Our own choice (e.g. Python, Hugging Face Transformers, LangChain, OpenCV). We find our own dataset and tools. |
| Integrity | The work must be our own. Plagiarism means disqualification. |

---

## 2. The problem (as stated)

### 2.1 Scenario

A **drone sits in a dock** and **monitors a fixed property every day**. The agent:

1. Takes in the drone's **telemetry** (e.g. position, altitude) and its **video feed**, and makes sense of both **as they arrive**.
2. **Recognises objects and activity** (e.g. *"a blue Ford F150 entered twice today"*) and **keeps them for later reference**.
3. **Raises alerts straight away** when something needs attention (e.g. *"person loitering near the main gate at midnight"*).

### 2.2 Required system capabilities

| # | Capability | Tag |
|---|---|---|
| C1 | Process **simulated** drone telemetry and video frames | [REQ] |
| C2 | Analyse the video to identify **objects and events** (vehicles, people, …) and **log them with context** | [REQ] |
| C3 | Raise **security and safety alerts** based on **rules we define** | [REQ] |
| C4 | **Index the video frame by frame** (e.g. a database or search tool). Flagged as possibly new to us: "use AI to learn it and build it" | [REQ] |

---

## 3. Deliverables

| Deliverable | What the PDF asks for | Tag |
|---|---|---|
| **Feature spec** | Short spec: value of the agent to a **property owner**, plus **2–3 key requirements**. | [REQ] |
| **Architecture** | Simple architecture for telemetry and video: data pipeline, storage, alerting. **Use AI to suggest or sanity-check it.** | [REQ] |
| **Prototype** | Any language (Python is fine). Simulate frames as text (`Frame 1: blue truck at gate`) and telemetry (`Time 00:01, location: gate`). **Use AI to generate at least one component** (e.g. detection logic or alert rules). | [REQ] |
| **Indexing** | Basic frame-by-frame index (e.g. frames stored with timestamps), queryable **by time** or **by object**. | [REQ] |
| **Testing** | Test cases that check behaviour, e.g. "truck logged correctly", "alert raised at midnight". **Use AI to help.** | [REQ] |

### 3.1 Expected output format (examples from the PDF) [REQ]

| Output | Example |
|---|---|
| Logs | `Blue Ford F150 spotted at garage, 12:00.` |
| Alerts | `Person loitering at main gate, 00:01.` |
| Indexed frames | Queryable by time or object, e.g. *"show all truck events."* |

---

## 4. Optional enhancements named by FlytBase ("Brownie points") [OPT]

1. **Dashboard:** a good-looking, presentable UI showing **logs, alerts and indexed frames**, easy to read and navigate.
2. **Video summary:** a **one-sentence AI summary** of the chosen video.
3. **Follow-up questions:** the agent answers questions such as *"What objects were in the video?"*

---

## 5. Evaluation

They **open the deployed link**, **read the report** and **watch the video**. They **do not review code**. Anything that matters must be visible in the live app, the report or the walkthrough.

| Criterion | What they look for (verbatim intent) | Weight |
|---|---|---|
| Correctness & model performance | Agent describes frames **meaningfully** and gives **relevant alerts and recommendations**. | 25% |
| Reasoning & scalability | Agent **keeps and uses context across the whole video**; we have thought about **how it would scale**. | 25% |
| Experimentation & innovation | A **fresh approach**, backed by a report explaining our reasoning and **what we tried**. | **30%** |
| Documentation & process | A clear report, a well-explained design, and a walkthrough that shows **how we actually work**. | 20% |

### 5.1 Requirements that appear only in the evaluation criteria [EVAL]

These are not in the "system should" list, but the scoring names them, so we treat them as required:

| Item | Source in the PDF |
|---|---|
| **Recommendations** alongside alerts | Correctness: "relevant alerts and recommendations"; Video: "agent recommendations". |
| **Context across the whole video** (memory across frames, not per-frame only) | Reasoning: "keeps and uses context across the whole video". The scenario's "entered twice today" also needs it. |
| **Scalability thinking** | Reasoning: "thought about how it would scale"; Video: "scale". |
| **Meaningful frame descriptions** | Correctness: "describes frames meaningfully". |
| **Context summaries** shown in the demo | Video split: "context summaries". |
| **Evidence of what we tried** (experiments, alternatives) | Innovation: "what you tried". |

---

## 6. Submission [REQ]

Three links. All are required, and all must be viewable by anyone with the link.

1. **Deployed link:** a live, working app they can try. **Not a GitHub link.** It must stay up during review.
2. **Report:** a short PDF or Google Doc, shared as a **Drive link**. It **carries as much weight as the build**.
3. **Video walkthrough:** **one** screen recording, **5–8 min**, **in our own voice** (no voiceover means **outright rejection**), on Google Drive, unlisted YouTube, Loom or similar.

### 6.1 What the report could include [OPT, mix and match]
- **Approach & design:** decisions, flowcharts, architecture diagrams.
- **Assumptions:** dataset and model choices.
- **Tool choices:** why these tools and configs (e.g. *why CLIP over BLIP*, why this agent design).
- **Testing:** incl. **dynamic inputs** and **emergency scenarios**.
- **Results:** example frame descriptions and agent recommendations.
- **AI tool usage:** specifics (e.g. *"Claude Code wrote the first agent, and I rewrote the prompt"*).
- **Next steps:** what we would do with more time.
- **New tools:** tools that were new to us (e.g. LangChain, VLMs); they value effort and learning.

### 6.2 Video split [REQ in spirit: "About" 80/20]
- **~80% demo:** video processing, context summaries, agent recommendations, scale, and anything new we built (frame descriptions, agent output, generated captions).
- **~20% process:** our **first prompt**, what we did **before** prompting, how we thought about the problem, and our prompts, IDE and terminal.

> The "process" part of the video and the "AI tool usage" part of the report need **real prompts as evidence**. We keep them in [`docs/prompt-log.md`](prompt-log.md) (see §10).

---

## 7. What makes this an *agentic* system (design intent) [ASSUME]

The role is *Agentic AI Engineer*, and the scenario asks the agent to "make sense of" a stream, "keep" what it saw and act on it. A pipeline that captions each frame with an LLM and prints the caption would satisfy C1–C4 on paper, but it would not be an agent. We set the bar higher on purpose: the system must show the six properties below, each visible in the app or the report.

| Property | What it means here | How it shows up | Linked requirement |
|---|---|---|---|
| **1. Stateful memory** | The agent keeps a world model of the property that persists across frames: tracked entities (e.g. "blue F150 #1"), visit counts, dwell times, last-seen zone, open alerts. | "Blue F150 entered **twice** today"; loitering detected from dwell, not from one frame. | C2, [EVAL] context across video |
| **2. Context retrieval** | Before deciding about a new frame, the agent pulls in relevant history from memory and the frame index (same entity earlier? same zone in the last N minutes? similar past events?). | Each decision record shows which past frames or events it used. | C4, [EVAL] context |
| **3. Rule evaluation** | Explicit, deterministic, testable rules (time windows, restricted zones, dwell thresholds, repeat visits, telemetry anomalies) run on every update. | "Person in gate zone > N s between 22:00–05:00 → HIGH". Unit-tested. | C3, Testing |
| **4. Decision-making** | The agent combines rule hits with retrieved context and decides whether to escalate, de-duplicate, downgrade (e.g. a known resident vehicle) or ignore. Each decision has a severity and a reason. | Alert severity plus a written rationale; duplicate alerts suppressed. | C3, [EVAL] relevant alerts |
| **5. Tool usage** | The reasoning layer acts through **named tools**, not free text: e.g. `query_index(time/object/zone)`, `get_entity_history(id)`, `evaluate_rules(event)`, `raise_alert(...)`, `recommend_action(...)`, `summarise(window)`. Follow-up Q&A uses the same tools. | Tool-call trace visible in the dashboard or logs. | C4, [OPT] follow-up Q&A |
| **6. Action recommendations** | Every alert comes with a concrete next step: e.g. "dispatch guard to main gate", "re-fly perimeter at 40 m", "flag plate for review", "no action: known vehicle". | Shown next to each alert. | [EVAL] recommendations |

**Agent loop (per incoming frame + telemetry):**

```
observe ─► perceive ─► update memory ─► retrieve context ─► evaluate rules
   ▲                                                            │
   │                                                            ▼
   └──── log + index ◄── act (alert / recommend / log) ◄── decide (LLM + tools)
```

**Split of responsibilities [ASSUME]:**
- **Deterministic code** owns everything that must be testable and fast: parsing, tracking, counting, dwell timers, rules and indexing.
- **The LLM** owns judgement and language: frame descriptions (if real video is used), choosing which tool to call, severity reasoning, recommendations, summaries and Q&A.
- **Why:** rules make "alert raised at midnight" testable and cheap. The LLM adds the "meaningful" and "relevant" quality the evaluators score. The LLM must never be the only reason an alert fires or is suppressed for a hard rule.

---

## 8. Engineering assumptions [ASSUME]

None of these are required by FlytBase. They are our current choices, to be confirmed or revised during design and explained in the report.

| # | Assumption | Why | Open to change? |
|---|---|---|---|
| A1 | **Python** backend | PDF says Python is fine; best ecosystem for CV and LLMs. | Low |
| A2 | Telemetry carries a **zone label** (gate, garage, perimeter, …), or we map coordinates to named zones | Alerts are phrased by location ("main gate"); the PDF's telemetry example already uses `location: gate`. | Low |
| A3 | **Rules + LLM hybrid** (see §7) | Testability plus quality of judgement. | Medium |
| A4 | **SQLite** (or similar) for the structured frame index and event log | Satisfies "query by time or by object" simply; easy to deploy. | Medium |
| A5 | **SQLite FTS5** for text search; semantic search (embeddings) **only if** evaluation shows a retrieval problem | FTS5 plus metadata filters meet C4; vectors add cost without proven need. | Low (decided D5) |
| A6 | Entity re-identification **by attributes** (type + colour + make/plate) rather than visual re-ID | Enough for "same F150 twice" in a text-simulated feed. | Medium |
| A7 | Start with **text-simulated frames** (the stated minimum); optionally add **one real clip, processed offline**, captioned (by a vision model via OpenRouter, only if needed) into the same frame format | The PDF requires simulation; real video is our bid for the 30% innovation score. No live streaming or full CV pipeline. | Low (decided D4) |
| A8 | "Midnight" means a **night window** (e.g. 22:00–05:00), configurable | A single-minute rule is brittle. | Medium |
| A9 | Single drone, single property for the prototype; multi-drone/multi-site is handled in the **scalability write-up** | Scope fits 2 days. | Low |
| A10 | Deployed on **Railway** (Docker + persistent volume) with a **React** dashboard served by FastAPI | Deployed link is mandatory; the dashboard is a brownie point. | Low (decided D2, D6) |
| A11 | **OpenRouter** as the single LLM gateway; our own Python agent loop executes the tools | One key for many model providers; models are swappable and comparable; hard-rule enforcement and tool permissions stay in our code. | Low (decided D1) |
| A12 | **Model per workload, chosen by benchmark** (extraction, decision, summary, Q&A); no model hard-coded | Lets us trade cost vs quality per task with evidence; feeds the *Experimentation* score. | Medium (D3) |

Decisions D1–D6 behind A4, A5, A7, A10–A12 are recorded in [architecture.md §15](architecture.md#15-decisions-signed-off-2026-12-15).

---

## 9. Example scenarios

| Scenario | Expected behaviour | Tag |
|---|---|---|
| Blue Ford F150 at garage at 12:00 | Log: `Blue Ford F150 spotted at garage, 12:00.` | [REQ] (PDF example) |
| Person loitering at main gate around midnight | Alert: `Person loitering at main gate, 00:01.` | [REQ] (PDF example) |
| "Show all truck events" | Index returns all truck frames/events with timestamps | [REQ] (PDF example) |
| Query by time range (e.g. 00:00–01:00) | Index returns frames in that window | [REQ] ("queryable by time") |
| Same F150 returns later the same day | Log plus context: "entered twice today" | [EVAL] (scenario + context criterion) |
| Each alert | Includes a recommended action | [EVAL] |
| "What objects were in the video?" | Answered from memory and index | [OPT] |
| End of video | One-sentence summary | [OPT] |
| Known resident vehicle at night | Logged, alert downgraded, with reason | [ASSUME] (decision-making demo) |
| Telemetry anomaly (altitude drop, battery low, GPS loss) | Safety alert plus recommendation (e.g. return to dock) | [ASSUME] (covers "safety" in C3 and "emergency scenarios") |
| Same loiterer seen across many frames | One alert, updated, not one per frame | [ASSUME] (de-duplication) |

---

## 10. Prompt engineering as a development artifact

The assignment scores **how we direct AI tools** (Documentation & process, 20%), asks the report for **specific AI usage**, and asks the video to show **our first prompt and our prompts**. So prompts are a deliverable, not a by-product.

We keep them in **[`docs/prompt-log.md`](prompt-log.md)**, recording for each significant prompt:
- **Stage** (spec, architecture, component generation, tests, debugging, …) and the **tool** used.
- The **prompt as written** (verbatim).
- **What came back**, and **what we kept, changed or rejected, and why**.
- For **runtime prompts** (the agent's own system/tool prompts): versioned, with the reason for each revision.

Two kinds of prompts are tracked separately:
1. **Development prompts:** what we asked Claude Code / other tools in order to build the system.
2. **Runtime prompts:** the prompts the agent itself uses (system prompt, tool descriptions, summary and Q&A prompts). These are part of the product and should be shown in the report.

---

## 11. Success checklist

**Mandatory [REQ]**
- [ ] Feature spec (value to property owner + 2–3 key requirements)
- [ ] Architecture (pipeline, storage, alerting), AI-suggested or AI-checked
- [ ] Prototype processing simulated telemetry + frames
- [ ] Object/event detection with contextual logging
- [ ] Rule-based security and safety alerts
- [ ] Frame-by-frame index, queryable by time and object
- [ ] Behavioural tests (e.g. truck logged, alert at midnight)
- [ ] At least one component AI-generated, and documented as such
- [ ] Deployed public link, kept live during review
- [ ] Report (PDF / Google Doc on Drive)
- [ ] 5–8 min walkthrough in our own voice (~80% demo / ~20% process)

**Scored by evaluation [EVAL]**
- [ ] Recommendations with alerts
- [ ] Context kept and used across the whole video
- [ ] Scalability thinking documented and shown
- [ ] Evidence of experiments and alternatives tried

**Optional [OPT]**
- [ ] Dashboard (logs, alerts, indexed frames)
- [ ] One-sentence video summary
- [ ] Follow-up Q&A

**Our own bar [ASSUME]**
- [ ] All six agentic properties (§7) visible in the app or report
- [ ] Prompt log kept up to date (§10)
- [ ] Every assumption in §8 justified or revised in the report
