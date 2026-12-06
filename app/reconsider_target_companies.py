"""Operator command: targeted reconsideration of stored Target Companies decisions.

Dry run by default (no writes, no sends, no LLM). Execution needs explicit identities or one
affected rule, a mandatory batch limit, and goes through the ordinary delivery path: existing
delivery/history deduplication, repost safeguard, availability (OPEN, confirmed within 24 h),
domain, technical and geography policies, and the review lane's daily quota. Paid analysis is
never implicit (``allow_analysis``). The analysis cache is never written; per-vacancy audit
records live in ``telegram_state`` under ``reconsideration:<source>:<id>``.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.company_watch import reconsideration as rc
from app.models import Decision, VacancyEvaluation

MAX_BATCH = 10
_AI = re.compile(r"\b(?:ai|llm|genai|generative|agent\w*|automation)\b", re.IGNORECASE)
_FINTECH_JVM = re.compile(r"\b(?:java|kotlin|jvm|spring|payments?|fintech|bank\w*|ledger)\b", re.IGNORECASE)


@dataclass
class Candidate:
    vacancy: object
    stored: VacancyEvaluation
    assessment: rc.Assessment
    availability: str
    stored_reason: str
    item: object | None = None  # routing recomputed with the corrected evaluation (group A)
    record: dict | None = None
    result: str = ""

    @property
    def identity(self) -> str:
        return f"{self.vacancy.source}:{self.vacancy.external_id}"

    def priority(self) -> tuple:
        v = self.vacancy
        nz = bool(re.search(r"new zealand|auckland|wellington|christchurch|\bnz\b", v.location or "", re.IGNORECASE))
        text = f"{v.title} {' '.join(self.stored.matched_points)}"
        kind = 0 if _FINTECH_JVM.search(text) else 1 if _AI.search(v.title or "") else 2
        return (0 if nz else 1, kind, -(self.stored.match_percentage or 0.0), v.published_at or "")


@dataclass
class Report:
    candidates: list[Candidate] = field(default_factory=list)
    selected: list[Candidate] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


def state_key(source: str, external_id: str) -> str:
    return f"{rc.STATE_PREFIX}{source}:{external_id}"


def collect_listings(companies) -> list:
    """Current public listings of the given companies (the same watchers as discovery)."""
    import app.cli as cli

    groups = [
        (cli.GreenhouseTargetWatcher(), [c for c in companies if cli.is_greenhouse_target(c)]),
        (cli.LeverTargetWatcher(), [c for c in companies if cli.is_lever_target(c)]),
        (cli.AshbyTargetWatcher(), [c for c in companies if cli.is_ashby_target(c)]),
        (cli.DatacomTargetWatcher(), [c for c in companies if cli.is_datacom_target(c)]),
        (cli.SmartRecruitersTargetWatcher(page_limit=100, max_pages=10, max_detail_fetches=100),
         [c for c in companies if cli.is_smartrecruiters_target(c) and cli._is_approved_smartrecruiters_company(c)]),
    ]
    return [v for watcher, selected in groups if selected for v in watcher.watch(selected).vacancies]


def assess(*, listings, cache, deliveries, chat_id, constraints, companies_by_name, domain_policy,
           lane_limit: int, now: datetime | None = None) -> list[Candidate]:
    """Classify every listed vacancy with a stored analysis. Read-only."""
    import app.cli as cli
    from app.company_watch.availability import AvailabilityStore
    from app.company_watch.reposts import find_protected_original
    from app.company_watch.review_lane import assess_review_lane
    from app.company_watch.selection_policy import apply_cached_technical_evidence

    availability = AvailabilityStore(deliveries)
    index = cache.repost_index()
    resolve = _language_resolver()

    def protected(source, external_id) -> bool:
        return (cli._target_company_already_delivered(deliveries, source=source, external_id=external_id, chat_id=chat_id)
                or deliveries.get_history_status(source, external_id) in {"APPLIED", "SKIPPED"})

    out, seen = [], set()
    for vacancy in listings:
        key = (vacancy.source, str(vacancy.external_id))
        cached = cache.get(vacancy)
        if key in seen or cached is None:
            continue
        seen.add(key)
        stored = cached.evaluation
        stored_selection = cached.delivery_selection or {}
        stored_reason = (f"{stored.decision.value}: {stored.decision_reason}"
                         + (f" | {stored_selection.get('disposition')}: {stored_selection.get('reason')}"
                            if stored_selection else ""))
        status = availability.reconsideration_status(vacancy.source, str(vacancy.external_id), now=now)
        original = find_protected_original(vacancy, index, protected)
        domain = cli.excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                            text=vacancy.description or "", policy=domain_policy)
        current = cli._current_target_company_policy(vacancy, evaluation=stored, constraints=constraints,
                                                     companies_by_name=companies_by_name, from_cache=True)
        replay = apply_cached_technical_evidence(vacancy, stored.model_copy(update={
            "requirement_logic_version": 1, "technical_blockers": [], "technical_review_points": []}))
        rules = rc.affected_rules(stored=stored, replay=replay, description=vacancy.description or "",
                                  stored_disposition=stored_selection.get("disposition"),
                                  current_selection=current.delivery_selection,
                                  experience_covered=resolve.covered(stored.gaps, vacancy.description or ""))
        result = rc.pre_checks(title=vacancy.title, protected=protected(*key),
                               repost_of=original[1] if original else None, availability=status, domain_reason=domain)
        item = None
        if result is not None:
            result.rules = rules
        else:
            resolved = resolve(stored, replay, vacancy.description or "") if "language-blocker" in rules else {}
            from app.requirement_evidence import language_hits
            result = rc.technical_verdict(
                stored=stored, replay=replay, rules=rules, title=vacancy.title,
                score=rc.corrected_score(stored, resolved) if resolved else None,
                remaining_language_gaps=[g for g in rc.remaining_language_gaps(stored, replay, language_hits, resolved)
                                         if g not in resolve.covered([g], vacancy.description or "")])
            if result.group == rc.A:
                item = cli._current_target_company_policy(
                    vacancy, evaluation=result.evaluation.model_copy(update={"requirement_logic_version": 2}),
                    constraints=constraints, companies_by_name=companies_by_name, from_cache=True)
                result = rc.route(result, item, lane_ready=lane_limit > 0)
                if result.outcome == "ROUTINE" and not cli._should_send_target_company_item(item):
                    result = rc.Assessment(rc.C, "the ordinary delivery policy would not send it", rules)
                if result.outcome == "REVIEW_LANE":
                    lane = assess_review_lane(
                        vacancy=vacancy, evaluation=item.evaluation, feasibility=item.feasibility,
                        selection=item.delivery_selection, recommendation=item.recommendation, domain_reason=domain,
                        history_status=None, delivered=False, availability=status, analyzed_at=None,
                        activated_at=None, historical_authorized=True)
                    if not lane.eligible:
                        result = rc.Assessment(rc.C, f"review lane: {lane.reason}", rules)
            elif result.group == rc.B:
                # Pay only when a strong result could actually be delivered under the current routing.
                hypothetical = stored.model_copy(update={"decision": Decision.STRONG_MATCH, "technical_blockers": [],
                                                         "technical_review_points": [], "requirement_logic_version": 2})
                probe = cli._current_target_company_policy(vacancy, evaluation=hypothetical, constraints=constraints,
                                                           companies_by_name=companies_by_name, from_cache=True)
                routed = rc.route(rc.Assessment(rc.A, "probe", rules), probe, lane_ready=True)
                if routed.outcome == "REVIEW_LANE":
                    lane = assess_review_lane(
                        vacancy=vacancy, evaluation=probe.evaluation, feasibility=probe.feasibility,
                        selection=probe.delivery_selection, recommendation=probe.recommendation, domain_reason=domain,
                        history_status=None, delivered=False, availability=status, analyzed_at=None,
                        activated_at=None, historical_authorized=True)
                    if not lane.eligible:
                        routed = rc.Assessment(rc.C, f"review lane: {lane.reason}")
                stale_flags = (probe.delivery_selection is not None
                               and probe.delivery_selection.reason.startswith("Unverified cached restrictions"))
                if routed.group == rc.C and stale_flags:
                    # Held only by restriction flags from the stale extraction: the fresh analysis re-derives them.
                    result.changes.append("routing: cached restriction flags are re-derived by the fresh analysis")
                elif routed.group == rc.C:
                    result = rc.Assessment(rc.C, f"even a strong result would be held: {routed.reason}", rules)
        out.append(Candidate(vacancy, stored, result, status[1], stored_reason, item))
    return sorted(out, key=lambda c: (c.assessment.group, c.priority()))


def _language_resolver():
    """Mode and weight of each stored language blocker the replay no longer finds (current profile/experience)."""
    from app.candidate_experience import load_candidate_experience
    from app.requirement_evidence import language_hits
    from app.requirement_matcher import (DEFAULT_SKILL_WEIGHT, _build_alias_lookup, _canonicalize,
                                         candidate_present_skills)
    from app.skills_profile_loader import SkillsProfileLoadError, load_candidate_skills

    try:
        profile = load_candidate_skills()
    except SkillsProfileLoadError:
        def unavailable(stored, replay, text):  # no profile: never invent a corrected score
            return {}
        unavailable.covered = lambda gaps, text: []
        return unavailable
    aliases = _build_alias_lookup(profile)
    weights = {_canonicalize(k, aliases): max(int(v), DEFAULT_SKILL_WEIGHT) for k, v in profile.skill_weights.items()}
    present = candidate_present_skills(profile)
    experience = load_candidate_experience()

    def resolve(stored, replay, text) -> dict[str, tuple[str, float]]:
        out = {}
        review = " ".join(replay.technical_review_points)
        for blocker in rc._language_blockers(stored.technical_blockers):
            for language in language_hits(blocker.rsplit(":", 1)[-1]):
                canonical = _canonicalize(language, aliases)
                weight = float(weights.get(canonical, DEFAULT_SKILL_WEIGHT))
                outcome = experience.assess(canonical, text, lambda n: _canonicalize(n, aliases))[0] if experience else None
                if f"language {language}" in review or outcome == "partial":
                    out[language] = ("partial", weight)
                elif canonical in present or outcome == "yes":
                    out[language] = ("yes", weight)
                else:
                    out[language] = ("optional", weight)
        return out

    def covered(gaps, text) -> list[str]:
        """Stored gaps that verified experience now covers (names only; levels are never reported)."""
        if experience is None:
            return []
        return [g for g in gaps
                if experience.assess(_canonicalize(g, aliases), text, lambda n: _canonicalize(n, aliases))[0]
                in {"yes", "partial"}]

    resolve.covered = covered
    return resolve


def select(candidates: list[Candidate], *, ids: set[str], rule: str | None) -> list[Candidate]:
    """Explicit identities ("<source>:<id>" or bare id) or every A/B candidate affected by ``rule``."""
    if ids:
        return [c for c in candidates if c.identity in ids or str(c.vacancy.external_id) in ids]
    if rule:
        return [c for c in candidates if c.assessment.group in {rc.A, rc.B} and rule in c.assessment.rules]
    return []


def execute(selected: list[Candidate], *, limit: int, deliveries, chat_id, telegram_client, settings,
            allow_analysis: bool, analyzer_factory, reassess, retry_interrupted: bool = False,
            now: datetime | None = None) -> dict[str, int]:
    """Deliver group A (and, only with ``allow_analysis``, analyse group B) up to ``limit`` actions.

    Idempotent: a vacancy recorded SENT, or already delivered, is never sent again. A CLAIMED
    (interrupted) or FAILED (the send raised: Telegram may still have delivered it) record is
    ambiguous and is skipped unless ``retry_interrupted``, which the operator passes only after
    confirming in Telegram that the original card did not arrive. A stored fresh analysis for the
    same description is reused (never paid for twice).
    """
    import app.cli as cli
    from app.company_watch.analysis_cache import vacancy_description_hash
    from app.company_watch.manual_review import ManualReviewQuota
    from app.company_watch.review_lane import QUOTA_KEY

    counts = {"sent": 0, "analyzed": 0, "deferred": 0, "skipped": 0, "send_errors": 0}
    quota = ManualReviewQuota(deliveries, limit=int(getattr(settings, "target_companies_review_daily_limit", 0) or 0),
                              state_key=QUOTA_KEY,
                              timezone_name=getattr(settings, "linkedin_manual_review_timezone", "Pacific/Auckland"),
                              clock=(lambda: now.timestamp()) if now is not None else time.time)
    stamp = lambda: (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")  # noqa: E731
    actions = 0
    for candidate in sorted(selected, key=lambda c: c.priority()):
        vacancy = candidate.vacancy
        key = state_key(vacancy.source, str(vacancy.external_id))
        record = json.loads(deliveries.get_state(key) or "{}")
        digest = vacancy_description_hash(vacancy)
        claim = cli._target_company_send_claim(deliveries, vacancy, chat_id)
        if claim is not None:
            candidate.result = (f"unresolved send claim ({claim}): confirm in Telegram, then "
                                "resolve-target-delivery --delivered or --not-delivered")
            counts["skipped"] += 1
            continue
        if record.get("status") == "SENT" or cli._target_company_already_delivered(
                deliveries, source=vacancy.source, external_id=vacancy.external_id, chat_id=chat_id):
            candidate.result = "already sent"
            counts["skipped"] += 1
            continue
        if record.get("status") in {"CLAIMED", "FAILED"} and not retry_interrupted:
            candidate.result = (f"{record['status'].lower()} earlier (delivery ambiguous): confirm in Telegram that "
                                "no card arrived, then rerun with --retry-interrupted")
            counts["skipped"] += 1
            continue
        if candidate.assessment.group == rc.B:
            if not allow_analysis:
                candidate.result = "needs paid analysis (--allow-analysis not given)"
                counts["skipped"] += 1
                continue
            if record.get("analysis") and record.get("description_hash") == digest:
                fresh = VacancyEvaluation.model_validate_json(record["analysis"])
            else:
                if actions >= limit:
                    counts["deferred"] += 1
                    candidate.result = "batch limit reached"
                    continue
                actions += 1
                fresh = analyzer_factory().analyze(vacancy.to_analysis_text(),
                                                   content_completeness=vacancy.content_completeness or "FULL")
                counts["analyzed"] += 1
                record = {"status": "ANALYZED", "at": stamp(), "description_hash": digest,
                          "analysis": fresh.model_dump_json()}
                deliveries.set_state(key, json.dumps(record, ensure_ascii=False))
            candidate = reassess(candidate, fresh)
            if candidate.assessment.group != rc.A:
                candidate.result = f"after fresh analysis: {candidate.assessment.reason}"
                continue
        if candidate.assessment.group != rc.A:
            candidate.result = f"not eligible: {candidate.assessment.reason}"
            counts["skipped"] += 1
            continue
        if actions >= limit:
            counts["deferred"] += 1
            candidate.result = "batch limit reached"
            continue
        lane = candidate.assessment.outcome == "REVIEW_LANE"
        if lane and not quota.reserve(candidate.identity):
            counts["deferred"] += 1
            candidate.result = "review lane daily limit reached; deferred"
            continue
        actions += 1
        deliveries.set_state(key, json.dumps({**record, "status": "CLAIMED", "at": stamp(), "description_hash": digest,
                                              "outcome": candidate.assessment.outcome}, ensure_ascii=False))
        sent = cli._deliver_target_company_item(candidate.item, deliveries=deliveries, telegram_client=telegram_client,
                                                chat_id=chat_id, review_lane=lane)
        if sent:
            counts["sent"] += 1
            candidate.result = f"sent ({candidate.assessment.outcome})"
            deliveries.set_state(key, json.dumps({**record, "status": "SENT", "at": stamp(), "description_hash": digest,
                                                  "outcome": candidate.assessment.outcome,
                                                  "changes": candidate.assessment.changes}, ensure_ascii=False))
        else:
            # The lane slot stays reserved (idempotent per vacancy): the card may have arrived.
            counts["send_errors"] += 1
            candidate.result = "send failed or refused; ambiguous: confirm in Telegram before --retry-interrupted"
            deliveries.set_state(key, json.dumps({**record, "status": "FAILED", "at": stamp(),
                                                  "description_hash": digest}, ensure_ascii=False))
    return counts


def reassess_with(candidate: Candidate, fresh: VacancyEvaluation, *, constraints, companies_by_name,
                  lane_limit: int) -> Candidate:
    """Route a fresh analysis (logic v2, current candidate context) with the same policies as group A."""
    import app.cli as cli
    from app.company_watch.review_lane import assess_review_lane

    item = cli._current_target_company_policy(candidate.vacancy, evaluation=fresh, constraints=constraints,
                                              companies_by_name=companies_by_name, from_cache=True)
    if item.evaluation.decision == Decision.IGNORE:
        candidate.assessment = rc.Assessment(rc.C, f"fresh analysis: {item.evaluation.decision_reason}")
        return candidate
    result = rc.route(rc.Assessment(rc.A, "fresh analysis", candidate.assessment.rules, ["fresh analysis"],
                                    evaluation=item.evaluation), item, lane_ready=lane_limit > 0)
    if result.outcome == "ROUTINE" and not cli._should_send_target_company_item(item):
        result = rc.Assessment(rc.C, "the ordinary delivery policy would not send it")
    if result.outcome == "REVIEW_LANE":
        lane = assess_review_lane(vacancy=candidate.vacancy, evaluation=item.evaluation, feasibility=item.feasibility,
                                  selection=item.delivery_selection, recommendation=item.recommendation,
                                  domain_reason=None, history_status=None, delivered=False, availability=(True, ""),
                                  analyzed_at=None, activated_at=None, historical_authorized=True)
        if not lane.eligible:
            result = rc.Assessment(rc.C, f"review lane: {lane.reason}")
    candidate.assessment, candidate.item = result, item
    return candidate


def describe(c: Candidate) -> str:
    v, a = c.vacancy, c.assessment
    f = c.item.feasibility if c.item is not None and c.item.feasibility is not None else None
    sponsorship = (f"visa={f.visa_sponsorship} relocation={f.relocation_support} "
                   f"work_rights={'required' if f.work_authorization_verified else 'not required'}") if f else "-"
    gaps = ", ".join((a.evaluation or c.stored).gaps[:5]) or "none"
    return (f"[{a.group}] {v.company} | {v.title} | {v.location} | {c.identity}\n"
            f"    published {v.published_at or '-'} | availability: {c.availability}\n"
            f"    stored: {c.stored_reason[:220]}\n"
            f"    rules: {', '.join(a.rules) or '-'} | changes: {'; '.join(a.changes) or '-'}\n"
            f"    gaps: {gaps} | {sponsorship}\n"
            f"    proposed: {a.outcome or a.reason} | fresh LLM analysis: {'yes (1 request)' if a.needs_llm else 'no'}"
            + (f"\n    result: {c.result}" if c.result else ""))
