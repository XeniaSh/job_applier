"""Small Habr source adapter using existing technical cache and policy mechanisms."""
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

from pydantic import BaseModel, ConfigDict, Field
import yaml

from app.application_language import apply_application_language
from app.collectors.habr_details import HabrDetailClient
from app.collectors.habr_rss import PREFILTER_TRACKS, HabrRSSConfig, canonical_habr_url, collect_rss, evaluate_record
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import TargetCompanyAnalysisCache
from app.company_watch.application_recommendation import ApplicationRecommendation, recommend_application
from app.company_watch.candidate_constraints import load_candidate_constraints
from app.company_watch.delivery_priority import employment_priority
from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
from app.company_watch.feasibility import ApplicationFeasibility, assess_application_feasibility
from app.company_watch.seniority import SeniorityClassification, classify_seniority
from app.company_watch.selection_policy import apply_cached_technical_evidence, select_delivery


class HabrDiscoveryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rss: HabrRSSConfig = Field(default_factory=HabrRSSConfig)
    interval_seconds: int = Field(default=3600, ge=300, le=86400)
    detail_ttl_seconds: int = Field(default=86400, ge=3600, le=604800)
    detail_request_interval_seconds: float = Field(default=1, ge=1, le=10, allow_inf_nan=False)
    max_detail_requests: int = Field(default=5, ge=0, le=20)
    initial_backlog_limit: int = Field(default=3, ge=1, le=20)
    batch_limit: int = Field(default=5, ge=1, le=20)
    # CHECK_MANUALLY cards for relevant POTENTIAL matches per local day (0 disables the lane). Only
    # vacancies analysed after the lane is first enabled qualify; the historical cache never does.
    potential_review_daily_limit: int = Field(default=0, ge=0, le=5)
    state_dir: Path = Path("data/habr")


def load_habr_config(path: Path) -> HabrDiscoveryConfig:
    return HabrDiscoveryConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class HabrPolicy:
    feasibility: ApplicationFeasibility
    recommendation: ApplicationRecommendation
    seniority: SeniorityClassification
    notices: tuple[str, ...]


def habr_policy(vacancy, evaluation, constraints) -> HabrPolicy:
    text = vacancy.description
    limits = list(evaluation.location_restrictions)
    # Extract only explicit source wording; a city, citizenship or phone is not a constraint.
    patterns = (
        r"(?:строго|только|проживание|нахождение|работа|работать|удал[её]нно,?)\s+вне (?:РФ|РБ|России|Беларуси)\b",
        r"(?:только|исключительно) (?:из|в|на территории) (?:РФ|РБ|России|Беларуси|Казахстана|Узбекистана)\b",
        r"(?:требуется|необходимо|обязательно|только) (?:гражданство|граждане|резидентство|резиденты) (?:РФ|РБ|России|Беларуси)\b",
    )
    for pattern in patterns:
        limits.extend(re.findall(pattern, text, re.I))
    worldwide = bool(re.search(r"из любой (?:страны|точки мира)|по всему миру", text, re.I))
    if re.search(r"\b(?:не|нельзя|невозможно)\b", text, re.I):
        worldwide = False
    no_visa = bool(re.search(r"(?:не (?:предоставляем|оказываем|предусмотрена)|без) визов\w* поддерж|визов\w* поддерж\w* не предостав", text, re.I))
    remote_route = bool(re.search(r"удал[её]н|\bremote\b", text, re.I))
    if re.search(r"no remote|not (?:a )?remote|(?:do not|cannot) (?:offer|support) remote|"
                 r"удал[её]н\w* (?:работа )?не (?:предусмотр|поддерж|предостав)|без удал[её]н", text, re.I):
        remote_route = False
    assessment = assess_application_feasibility(
        vacancy_text=text, location=vacancy.location,
        remote_type="country_limited" if limits else ("worldwide" if worldwide else (
            evaluation.remote_type if evaluation.remote_type in {"country_limited", "hybrid", "onsite"} else "unknown")),
        visa_sponsorship="no" if no_visa else evaluation.visa_sponsorship,
        relocation_support=evaluation.relocation_support,
        work_authorization_requirement=evaluation.work_authorization_requirement,
        language_requirements=evaluation.language_requirements, location_restrictions=limits,
        alternative_remote_route=remote_route,
    )
    seniority = classify_seniority(vacancy.title)
    if seniority.label == "UNKNOWN":
        # RSS grade is an explicit vacancy fact, not an inferred experience claim.
        grade = re.search(r"#(junior|intern|lead|senior|middle)\b", text, re.I)
        if grade:
            prefix = {"middle": "mid-level", "lead": "team lead"}.get(grade[1].lower(), grade[1])
            seniority = classify_seniority(prefix + " " + vacancy.title)
    recommendation = recommend_application(decision=evaluation.decision, feasibility=assessment,
                                            constraints=constraints, location=vacancy.location, seniority=seniority)
    if recommendation.label != "SKIP":
        recommendation = ApplicationRecommendation("CHECK_MANUALLY", ["confirm country, employment entity and personal eligibility"])
    notices = ["Страна договора и юридическое лицо: проверить условия оформления."]
    if re.search(r"оформлен\w* по ТК РФ|трудов\w* договор.{0,30}ТК РФ", text, re.I):
        notices[0] = "Оформление по ТК РФ указано; возможность работы из-за рубежа и юрлицо уточнить."
    if assessment.remote_type != "worldwide":
        notices.append("Remote: разрешённые страны неизвестны или ограничены — CHECK_MANUALLY.")
    else:
        notices.append("Worldwide указан в тексте; личные права и оформление требуют проверки — CHECK_MANUALLY.")
    if limits:
        notices.append("Явные ограничения стран/статуса указаны в вакансии; проверить совместимость.")
    if vacancy.content_completeness != "FULL":
        notices.append("Описание неполное: доступен RSS/частичный текст, требования нужно проверить вручную.")
    if re.search(r"конечн\w* клиент|наш\w* клиент|для клиента|заказчик|разных работодателей|аутстафф|outstaff|entertainment|индустри\w* развлечений", text, re.I):
        notices.append("Домен работодателя/конечного клиента требует уточнения.")
    return HabrPolicy(assessment, recommendation, seniority, tuple(notices))


# Pool statuses. "potential" awaits a manual-review slot; "potential_hold" is a POTENTIAL result outside
# the lane (lane disabled or analysed before activation); "delivered" is in the shared delivery history.
PENDING_STATUSES = frozenset({"new", "strong", "potential"})
POTENTIAL_ACTIVATION_KEY = "potential_review_activated_at"
DETAIL_WAIT_POLLS = 3  # polls a vacancy may wait for its detail page before the RSS-summary fallback
POTENTIAL_QUOTA_KEY = "habr_potential_review_quota"
POTENTIAL_REVIEW_ROUTE = "CHECK_MANUALLY — POTENTIAL match, below the STRONG threshold: review the gaps before applying"
POTENTIAL_REVIEW_INFO = ("Habr POTENTIAL review (separate daily limit): the technical fit is partial; "
                         "requirements and employment conditions need manual confirmation.")


def potential_review_note(evaluation) -> str:
    """The analysis's own gaps and open technical questions; nothing is inferred here."""
    points = list(dict.fromkeys([*evaluation.gaps, *evaluation.technical_review_points]))[:4]
    if not points:
        return "Gaps: the analysis did not itemise them; check the requirements in the posting."
    return "Gaps and uncertainties: " + "; ".join(points)


class HabrDiscovery:
    def __init__(self, config: HabrDiscoveryConfig, *, was_sent, log=lambda _: None, clock=time.time,
                 rss_fetch=collect_rss, detail_factory=HabrDetailClient, constraints=None, eligible_decision=None,
                 review_quota=None):
        self.config, self.was_sent, self.log, self.clock = config, was_sent, log, clock
        # Shared ManualReviewQuota (reserve before send, release on failure); None disables the lane.
        self.review_quota = review_quota if config.potential_review_daily_limit > 0 else None
        self.outcome: Counter = Counter()  # per-cycle analysis counters for the outcome log line
        self.rss_fetch, self.detail_factory = rss_fetch, detail_factory
        self.eligible_decision = eligible_decision or (lambda decision: decision == "STRONG_MATCH")
        self.constraints = constraints if constraints is not None else load_candidate_constraints()
        self.state_path = config.state_dir / "discovery.json"
        self.state = {}
        if self.state_path.exists():
            try:
                self.state = json.loads(self.state_path.read_text())
                if not isinstance(self.state, dict) or self.state.get("version") != 1:
                    raise ValueError("invalid state")
            except (OSError, ValueError) as exc:
                raise ValueError("invalid Habr discovery state") from exc
        self.analysis_cache = TargetCompanyAnalysisCache(config.state_dir / "analysis.json")
        self.analysis_cache.load()

    def _save(self):
        self.state["version"] = 1
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.state, ensure_ascii=False))
        temp.replace(self.state_path)

    @staticmethod
    def _key(vacancy):
        # Keep pubDate bumps out of the technical key; include relevant metadata
        # and completeness so RSS->full upgrades are analyzed at most once each.
        return replace(vacancy, description="\n".join([vacancy.title, vacancy.company or "", vacancy.location or "",
                                                     vacancy.content_completeness or "PARTIAL", vacancy.description]))

    def analyze(self, vacancy, analyzer):
        cached = self.analysis_cache.get(self._key(vacancy))
        if cached:
            evaluation = cached.evaluation
            self.outcome["cache_hits"] += 1
            self.log("Habr analysis: cache_hit=1")
        else:
            try:
                evaluation = analyzer.analyze(vacancy.to_analysis_text(), content_completeness=vacancy.content_completeness or "PARTIAL")
            except Exception:
                self.outcome["errors"] += 1
                self.state.setdefault("analysis_retry_after", {})[vacancy.external_id] = self.clock() + self.config.interval_seconds
                self._save()
                raise
            self.outcome["newly_analyzed"] += 1
        evaluation = apply_cached_technical_evidence(vacancy, evaluation)
        # The Habr listing is not the application when it happens on the employer's site (often a translation).
        evaluation = apply_application_language(
            evaluation, text=vacancy.description, external_application=vacancy.external_application,
            posting_country=vacancy.posting_country,
            profiles=getattr(getattr(analyzer, "_resume_profiles", None), "profiles", None))
        policy = habr_policy(vacancy, evaluation, self.constraints)
        selection = select_delivery(vacancy, evaluation, policy.feasibility, recommendation=policy.recommendation)
        if not cached:
            self.analysis_cache.put(self._key(vacancy), evaluation=evaluation, feasibility=policy.feasibility,
                                    recommendation=policy.recommendation, seniority=policy.seniority,
                                    delivery_selection=selection.to_record())
            self.analysis_cache.save()
        elif self.analysis_cache.refresh_policy(self._key(vacancy), feasibility=policy.feasibility,
                recommendation=policy.recommendation, seniority=policy.seniority, delivery_selection=selection.to_record()):
            self.analysis_cache.save()
        return evaluation, policy

    def review_eligible(self, vacancy, decision: str) -> bool:
        """A POTENTIAL result that may use the bounded Habr manual-review lane (no new LLM request).

        The global threshold is unchanged: when it already admits POTENTIAL, the ordinary path delivers.
        Only analyses stored after the lane's activation qualify, so enabling it never sends the backlog.
        """
        if self.review_quota is None or decision != "POTENTIAL_MATCH" or self.eligible_decision(decision):
            return False
        activated = _parse_time(self.state.get(POTENTIAL_ACTIVATION_KEY))
        analyzed = _parse_time(self.analysis_cache.analyzed_at(self._key(vacancy)))
        return bool(activated and analyzed and analyzed >= activated)

    def review_has_room(self, vacancy) -> bool:
        """True when a slot is free today or this vacancy already holds one (retry after a failed send)."""
        if self.review_quota is None:
            return False
        return f"{vacancy.source}:{vacancy.external_id}" in self.review_quota.used() or self.review_quota.remaining() > 0

    def _status(self, vacancy) -> str:
        if self.was_sent(vacancy):
            return "delivered"
        cached = self.analysis_cache.get(self._key(vacancy))
        if not cached:
            return "new"
        evaluation = apply_cached_technical_evidence(vacancy, cached.evaluation)
        policy = habr_policy(vacancy, evaluation, self.constraints)
        selection = select_delivery(vacancy, evaluation, policy.feasibility, recommendation=policy.recommendation)
        if self.analysis_cache.refresh_policy(self._key(vacancy), feasibility=policy.feasibility,
                recommendation=policy.recommendation, seniority=policy.seniority, delivery_selection=selection.to_record()):
            self.analysis_cache.save()
        decision = evaluation.decision.value
        if policy.recommendation.label == "SKIP" or selection.disposition != "ROUTINE":
            return "rejected"
        if self.eligible_decision(decision):
            return "strong"
        if self.review_eligible(vacancy, decision):
            return "potential"
        return "potential_hold" if decision == "POTENTIAL_MATCH" else "rejected"

    def _resolved(self, vacancy):
        return self._status(vacancy) not in PENDING_STATUSES

    def collect(self) -> list[NormalizedVacancy]:
        now = self.clock()
        self.outcome = Counter()
        policy = load_domain_policy()
        if self.review_quota is not None and POTENTIAL_ACTIVATION_KEY not in self.state:
            # Persisted once: analyses stored before this moment never use the lane. Wall-clock time, the
            # same base as the analysis cache's analyzed_at.
            self.state[POTENTIAL_ACTIVATION_KEY] = datetime.now(timezone.utc).isoformat()
            self._save()
        due = "last_attempt" not in self.state or now - self.state["last_attempt"] >= self.config.interval_seconds
        if due:
            result = self.rss_fetch(self.config.rss)
            self.state["last_attempt"] = now
            # Failures keep the old pool for retry/delivery without new LLM work.
            if any(feed.pages for feed in result.feeds):
                candidates = []
                tracks, rejected = Counter(), Counter()
                stale = already_delivered = 0
                for record in result.records:
                    row = evaluate_record(record, policy=policy, now=datetime.fromtimestamp(now, timezone.utc),
                                          max_age_days=self.config.rss.max_age_days)
                    if not row["fresh"]:
                        stale += 1
                    elif not row["analysis_candidate"]:
                        rejected[row["prefilter_reason"]] += 1
                    elif self.was_sent(record.vacancy):
                        already_delivered += 1
                    else:
                        tracks[row["prefilter_track"]] += 1
                        candidates.append(record.vacancy)
                candidates.sort(key=lambda v: (employment_priority(v), -(datetime.fromisoformat(v.published_at).timestamp())))
                details = self.detail_factory(self.config.state_dir / "details.json", timeout=self.config.rss.timeout_seconds,
                    ttl_seconds=self.config.detail_ttl_seconds, min_interval_seconds=self.config.detail_request_interval_seconds)
                pool, awaiting_detail = [], []
                waiting_since = dict(self.state.get("awaiting_detail_since", {}))
                complete = partial = unavailable = expired = domain_excluded = 0
                for vacancy in candidates[:100]:
                    detail = details.fetch(vacancy.url, allow_network=details.requests < self.config.max_detail_requests)
                    if detail.expired:
                        expired += 1
                        continue
                    complete += detail.completeness == "FULL"
                    partial += detail.completeness == "PARTIAL"
                    unavailable += detail.completeness == "UNAVAILABLE" and detail.status != "budget_limit"
                    description = "RSS summary:\n" + vacancy.description
                    if detail.text:
                        description += "\nPublished vacancy description:\n" + detail.text
                    enriched = replace(vacancy, description=description,
                                       content_completeness="FULL" if detail.completeness == "FULL" else "PARTIAL",
                                       external_application=detail.external_application,
                                       posting_country=detail.country or None)
                    if excluded_domain_reason(company=enriched.company or "", source="habr", text=description, policy=policy):
                        domain_excluded += 1
                        continue
                    pool.append(enriched)
                    if detail.status == "budget_limit":
                        # Not fetched yet only because of this poll's request budget: wait for a later poll
                        # instead of spending an analysis on the RSS summary and a second one after the upgrade.
                        # Bounded: after DETAIL_WAIT_POLLS polls it is analysed from the RSS summary, so
                        # repeatedly refreshed higher-priority details can never starve it.
                        since = waiting_since.setdefault(vacancy.external_id, now)
                        if now - since < DETAIL_WAIT_POLLS * self.config.interval_seconds:
                            awaiting_detail.append(vacancy.external_id)
                    else:
                        waiting_since.pop(vacancy.external_id, None)
                pool_ids = {v.external_id for v in pool}
                self.state["awaiting_detail_since"] = {k: t for k, t in waiting_since.items() if k in pool_ids}
                self.state["pool"] = [asdict(v) for v in pool]
                self.state["awaiting_detail"] = awaiting_detail
                if "bootstrap_ids" not in self.state:
                    self.state["bootstrap_ids"] = [v.external_id for v in pool]
                statuses = {v.external_id: self._status(v) for v in pool}
                pending = [v for v in pool if statuses[v.external_id] in {"new", "strong"}
                           and v.external_id not in awaiting_detail]
                # Review candidates go last and only up to today's free slots, so they never displace
                # new or STRONG vacancies from the batch.
                room = self.review_quota.remaining() if self.review_quota is not None else 0
                review_deferred = 0
                for v in pool:
                    if statuses[v.external_id] == "potential" and v.external_id not in awaiting_detail:
                        held = f"habr:{v.external_id}" in self.review_quota.used()
                        if held or room > 0:
                            pending.append(v)
                            room -= 0 if held else 1
                        else:
                            review_deferred += 1  # stays cached; considered again at a later poll
                self.state["review_deferred"] = review_deferred
                limit = min(self.config.batch_limit, self.config.initial_backlog_limit) if any(
                    v.external_id in self.state["bootstrap_ids"] for v in pending) else self.config.batch_limit
                self.state["batch_ids"] = [v.external_id for v in pending[:limit]]
                errors = sum(f.stop not in {"empty", "page_limit", "repeated_page"} for f in result.feeds)
                counts = Counter(statuses.values())
                self.log(f"Habr collect: raw={sum(f.raw for f in result.feeds)} unique={len(result.records)} stale={stale} "
                         f"accepted={sum(tracks.values())} " + " ".join(f"accepted_{t}={tracks[t]}" for t in PREFILTER_TRACKS)
                         + f" rejected={sum(rejected.values())} rejected_by=" + _reasons(rejected)
                         + f" already_delivered={already_delivered} candidate={len(candidates)} full={complete} partial={partial} "
                         f"unavailable={unavailable} expired={expired} domain_excluded={domain_excluded} "
                         f"awaiting_detail={len(awaiting_detail)} cached_strong={counts['strong']} "
                         f"cached_potential_review={counts['potential']} cached_potential_hold={counts['potential_hold']} "
                         f"cached_rejected={counts['rejected']} uncached={counts['new']} "
                         f"detail_requests={details.requests} cache_hits={details.cache_hits} feed_errors={errors}")
            else:
                codes = ",".join(f.stop + ":" + str(f.status) for f in result.feeds)
                self.log("Habr collect: rss_unavailable=" + codes)
            self._save()
        selected = []
        cycle = Counter()
        review_room = self.review_quota.remaining() if self.review_quota is not None else 0
        for data in self.state.get("pool", []):
            vacancy = NormalizedVacancy(**data)
            identity = canonical_habr_url(vacancy.url)
            if (not identity or identity[0] != vacancy.external_id or vacancy.source != "habr"
                    or vacancy.external_id not in self.state.get("batch_ids", []) or self.was_sent(vacancy)):
                continue
            if self.state.get("analysis_retry_after", {}).get(vacancy.external_id, 0) > now:
                continue
            published = datetime.fromisoformat(vacancy.published_at) if vacancy.published_at else None
            if not published or not 0 <= now - published.timestamp() <= self.config.rss.max_age_days * 86400:
                continue
            status = self._status(vacancy)
            if status not in PENDING_STATUSES:
                continue
            if status == "potential":
                held = f"habr:{vacancy.external_id}" in self.review_quota.used()
                if not held and review_room <= 0:
                    cycle["deferred_by_limit"] += 1  # stays cached; eligible again when a slot is free
                    continue
                review_room -= 0 if held else 1
            cycle[status] += 1
            selected.append(vacancy)
        self.log(f"Habr batch: selected={len(selected)} new={cycle['new']} cached_strong={cycle['strong']} "
                 f"review={cycle['potential']} deferred_by_limit={cycle['deferred_by_limit'] + self.state.get('review_deferred', 0)} "
                 f"awaiting_detail={len(self.state.get('awaiting_detail', []))} poll_due={int(due)} "
                 f"initial_limit={self.config.initial_backlog_limit}")
        self.outcome["deferred_by_limit"] = cycle["deferred_by_limit"] + self.state.get("review_deferred", 0)
        return selected


def _reasons(counts: Counter) -> str:
    return ",".join(f"{reason}:{count}" for reason, count in sorted(counts.items())) or "0"


def _parse_time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment
