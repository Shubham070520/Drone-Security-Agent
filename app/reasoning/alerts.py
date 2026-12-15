"""Alert manager: de-duplication, lifecycle and the hard-rule guardrail (architecture §4.5-4.6).

- **De-dup (EC-ALERT-01/02):** a hit with the same key `(rule, entity, zone)` within the rule's
  cooldown updates the open alert instead of opening a new one. Latched telemetry/gap rules are
  keyed by rule only and stay open until resolved.
- **Lifecycle:** open -> updated -> acknowledged -> resolved. Resolved alerts are never reopened;
  a new hit opens a new alert (EC-ALERT-04). An acknowledged alert stays acknowledged when new
  evidence arrives (EC-ALERT-03). Illegal transitions raise `AlertTransitionError` (EC-ALERT-09).
- **Guardrail (EC-GUARD-01/02):** `apply_decision` refuses `suppress`/`downgrade` on a hard alert
  and never lowers its severity. This is enforced here, in code, not by a prompt.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.models import Alert, AlertStatus, Decision, RuleHit, Severity
from app.reasoning.rules import Rule
from app.timeutil import from_db, to_db

MAX_EVIDENCE = 20
AGENT_RULE_ID = "AGENT"  # alerts raised by the decision agent's raise_alert tool
AlertKey = tuple[str, str | None, str | None]


class AlertTransitionError(ValueError):
    """An alert cannot move to the requested status."""


@dataclass(frozen=True)
class AlertChange:
    kind: Literal["opened", "updated", "acknowledged", "resolved", "decision"]
    alert: Alert
    note: str | None = None


DecisionOutcome = Literal[
    "applied", "blocked_by_guardrail", "rejected", "annotation_only", "orphan"
]


@dataclass(frozen=True)
class DecisionResult:
    outcome: DecisionOutcome
    alert: Alert | None
    note: str


class AlertManager:
    def __init__(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        rules: dict[str, Rule],
        alerts: list[Alert] | None = None,
    ) -> None:
        self.conn = conn
        self.run_id = run_id
        self.rules = rules
        self.alerts: dict[int, Alert] = {}
        self._latest: dict[AlertKey, int] = {}
        for alert in sorted(alerts or [], key=lambda a: a.alert_id or 0):
            self.alerts[alert.alert_id] = alert  # type: ignore[index]
            key = self._key_of(alert.rule_id, alert.entity_id, alert.zone, alert.drone_id)
            self._latest[key] = alert.alert_id  # type: ignore[assignment]

    def _key_of(
        self, rule_id: str, entity_id: str | None, zone: str | None, drone_id: str | None = None
    ) -> AlertKey:
        rule = self.rules.get(rule_id)
        if rule is not None and rule.latched:
            return (rule_id, f"drone:{drone_id}", None)  # one per drone (EC-IN-16)
        if rule is not None and rule.dedupe == "entity":
            return (rule_id, entity_id, None)
        return (rule_id, entity_id, zone)

    # -- hits ------------------------------------------------------------------

    def handle_hit(self, hit: RuleHit) -> AlertChange:
        rule = self.rules[hit.rule_id]
        key = self._key_of(hit.rule_id, hit.entity_id, hit.zone, hit.drone_id)
        existing = self.alerts.get(self._latest.get(key, -1))
        if existing is not None and existing.status != AlertStatus.RESOLVED:
            within = (hit.t - existing.last_t).total_seconds() <= rule.cooldown_s
            if rule.latched or within:
                return self._update(existing, hit)
        alert = Alert(
            rule_id=hit.rule_id,
            severity=hit.severity,
            hard=hit.hard,
            entity_id=hit.entity_id,
            zone=hit.zone,
            drone_id=hit.drone_id,
            first_t=hit.t,
            last_t=hit.t,
            message=hit.template_message,
            evidence_frame_ids=list(hit.evidence_frame_ids),
        )
        self._insert(alert)
        self._latest[key] = alert.alert_id  # type: ignore[assignment]
        return AlertChange("opened", alert)

    def _update(self, alert: Alert, hit: RuleHit) -> AlertChange:
        alert.last_t = max(alert.last_t, hit.t)
        alert.severity = Severity.highest(alert.severity, hit.severity)
        alert.evidence_frame_ids = _merge(alert.evidence_frame_ids, hit.evidence_frame_ids)
        alert.updates += 1
        if alert.status == AlertStatus.OPEN:
            alert.status = AlertStatus.UPDATED
        self._save(alert)
        return AlertChange("updated", alert)

    # -- lifecycle -------------------------------------------------------------

    def acknowledge(self, alert_id: int) -> AlertChange:
        alert = self._get(alert_id)
        if alert.status == AlertStatus.RESOLVED:
            raise AlertTransitionError(f"alert {alert_id} is resolved and cannot be acknowledged")
        alert.status = AlertStatus.ACKNOWLEDGED
        self._save(alert)
        return AlertChange("acknowledged", alert)

    def resolve(self, alert_id: int, t: datetime, reason: str) -> AlertChange:
        alert = self._get(alert_id)
        if alert.status == AlertStatus.RESOLVED:
            raise AlertTransitionError(f"alert {alert_id} is already resolved")
        alert.status = AlertStatus.RESOLVED
        alert.resolved_t = t
        alert.note = reason
        self._save(alert)
        return AlertChange("resolved", alert, reason)

    def resolve_latched(
        self, rule_id: str, drone_id: str | None, t: datetime, reason: str
    ) -> list[AlertChange]:
        alert = self.alerts.get(self._latest.get(self._key_of(rule_id, None, None, drone_id), -1))
        if alert is None or alert.status == AlertStatus.RESOLVED or t < alert.last_t:
            return []  # a reading older than the alert's latest evidence can't clear it
        return [self.resolve(alert.alert_id, t, reason)]  # type: ignore[arg-type]

    def resolve_on_leave(
        self, entity_id: str, zone: str, t: datetime, reason: str
    ) -> list[AlertChange]:
        """The entity left the zone: resolve its open zone-bound alerts there.

        Rules with `resolve_on_leave: false` (fire, smoke) are left to expire instead: a later
        frame that doesn't mention the fire doesn't mean it is out.
        """
        changes = []
        for rule in self.rules.values():
            if rule.kind != "entity" or rule.dedupe != "entity_zone" or not rule.resolve_on_leave:
                continue
            alert = self.alerts.get(self._latest.get((rule.id, entity_id, zone), -1))
            if alert is not None and alert.status != AlertStatus.RESOLVED:
                changes.append(self.resolve(alert.alert_id, t, reason))  # type: ignore[arg-type]
        return changes

    def expire(self, now: datetime) -> list[AlertChange]:
        """Resolve non-latched alerts with no new evidence for longer than their cooldown."""
        changes = []
        for alert in list(self.alerts.values()):
            rule = self.rules.get(alert.rule_id)
            if rule is None or rule.latched or alert.status == AlertStatus.RESOLVED:
                continue
            idle = (now - alert.last_t).total_seconds()
            if idle > rule.cooldown_s:
                reason = f"no new evidence for {round(rule.cooldown_s / 60)} min"
                changes.append(self.resolve(alert.alert_id, now, reason))  # type: ignore[arg-type]
        return changes

    def open_agent_alert(
        self,
        *,
        t: datetime,
        severity: Severity,
        message: str,
        rationale: str,
        recommendation: str,
        zone: str | None = None,
        entity_id: str | None = None,
        evidence_frame_ids: list[int] | None = None,
    ) -> AlertChange:
        """An alert the agent raised itself (no rule fired). Always soft; never expires."""
        alert = Alert(
            rule_id=AGENT_RULE_ID,
            severity=severity,
            hard=False,
            entity_id=entity_id,
            zone=zone,
            first_t=t,
            last_t=t,
            message=message,
            rationale=rationale,
            recommendation=recommendation,
            evidence_frame_ids=list(evidence_frame_ids or []),
        )
        self._insert(alert)
        return AlertChange("opened", alert)

    def open_alerts(self) -> list[Alert]:
        return [a for a in self.alerts.values() if a.status != AlertStatus.RESOLVED]

    # -- decisions (Phase 4 plugs the decision agent in here) -------------------

    def apply_decision(self, alert_id: int, decision: Decision) -> DecisionResult:
        alert = self.alerts.get(alert_id)
        if alert is None:
            return DecisionResult("orphan", None, f"no alert {alert_id}")  # EC-ALERT-06
        if alert.status == AlertStatus.RESOLVED:
            # EC-ALERT-05: keep the analysis, don't change status or severity.
            alert.rationale = decision.rationale
            alert.recommendation = decision.recommendation
            self._save(alert)
            return DecisionResult("annotation_only", alert, "alert already resolved")

        if decision.action in ("suppress", "downgrade"):
            if alert.hard:
                alert.note = f"guardrail: LLM asked to {decision.action} a hard-rule alert; ignored"
                self._save(alert)
                return DecisionResult("blocked_by_guardrail", alert, alert.note)
            if not decision.rationale.strip():
                return DecisionResult("rejected", alert, "a downgrade needs a written reason")
            alert.rationale = decision.rationale
            alert.recommendation = decision.recommendation
            if decision.action == "downgrade":
                alert.severity = decision.severity
                self._save(alert)
                return DecisionResult("applied", alert, "downgraded")
            self._save(alert)
            self.resolve(alert_id, alert.last_t, f"suppressed by agent: {decision.rationale}")
            return DecisionResult("applied", alert, "suppressed")

        # raise / update_existing: add analysis; a hard alert's severity can only go up.
        # Callers pass only evidence frames that exist in the run (EC-AGENT-12).
        if alert.hard:
            alert.severity = Severity.highest(alert.severity, decision.severity)
        else:
            alert.severity = decision.severity
        alert.rationale = decision.rationale
        alert.recommendation = decision.recommendation
        alert.evidence_frame_ids = _merge(alert.evidence_frame_ids, decision.evidence_frame_ids)
        self._save(alert)
        return DecisionResult("applied", alert, "analysis added")

    # -- persistence -------------------------------------------------------------

    def _get(self, alert_id: int) -> Alert:
        if alert_id not in self.alerts:
            raise KeyError(f"no alert {alert_id}")
        return self.alerts[alert_id]

    def _row(self, a: Alert) -> tuple:
        return (
            a.rule_id,
            a.severity.value,
            a.status.value,
            int(a.hard),
            a.entity_id,
            a.zone,
            to_db(a.first_t),
            to_db(a.last_t),
            a.message,
            a.rationale,
            a.recommendation,
            json.dumps(a.evidence_frame_ids),
            to_db(a.resolved_t) if a.resolved_t else None,
            a.note,
            a.updates,
            a.drone_id,
        )

    def _insert(self, alert: Alert) -> None:
        cur = self.conn.execute(
            "INSERT INTO alerts (rule_id, severity, status, hard, entity_id, zone, first_t, "
            "last_t, message, rationale, recommendation, evidence_frame_ids, resolved_t, note, "
            "updates, drone_id, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*self._row(alert), self.run_id),
        )
        alert.alert_id = int(cur.lastrowid)  # type: ignore[arg-type]
        self.alerts[alert.alert_id] = alert

    def _save(self, alert: Alert) -> None:
        self.conn.execute(
            "UPDATE alerts SET rule_id = ?, severity = ?, status = ?, hard = ?, entity_id = ?, "
            "zone = ?, first_t = ?, last_t = ?, message = ?, rationale = ?, recommendation = ?, "
            "evidence_frame_ids = ?, resolved_t = ?, note = ?, updates = ?, drone_id = ? "
            "WHERE alert_id = ?",
            (*self._row(alert), alert.alert_id),
        )


def _merge(existing: list[int], new: tuple[int, ...] | list[int]) -> list[int]:
    merged = list(existing)
    for frame_id in new:
        if frame_id not in merged:
            merged.append(frame_id)
    return merged[-MAX_EVIDENCE:]


def load_alerts(conn: sqlite3.Connection, run_id: int) -> list[Alert]:
    rows = conn.execute("SELECT * FROM alerts WHERE run_id = ? ORDER BY alert_id", (run_id,))
    return [
        Alert(
            alert_id=r["alert_id"],
            rule_id=r["rule_id"],
            severity=r["severity"],
            status=r["status"],
            hard=bool(r["hard"]),
            entity_id=r["entity_id"],
            zone=r["zone"],
            drone_id=r["drone_id"],
            first_t=from_db(r["first_t"]),
            last_t=from_db(r["last_t"]),
            message=r["message"],
            rationale=r["rationale"],
            recommendation=r["recommendation"],
            evidence_frame_ids=json.loads(r["evidence_frame_ids"] or "[]"),
            resolved_t=from_db(r["resolved_t"]) if r["resolved_t"] else None,
            note=r["note"],
            updates=r["updates"],
        )
        for r in rows.fetchall()
    ]
