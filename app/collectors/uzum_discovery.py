"""Default-off Uzum discovery; shared generic analysis/delivery handles decisions."""
from dataclasses import asdict
import json
import math
from pathlib import Path
import time

from pydantic import Field
import yaml

from app.collectors.uzum_public import UzumPilotConfig, UzumPublicPilot, canonical_uzum_url, relevant_title
from app.collectors.vacancy_collector import NormalizedVacancy


class UzumDiscoveryConfig(UzumPilotConfig):
    interval_seconds: int = Field(default=3600, ge=300, le=86400)
    detail_ttl_seconds: int = Field(default=21600, ge=3600, le=604800)
    state_dir: Path = Path("data/uzum")


def load_uzum_config(path: Path) -> UzumDiscoveryConfig:
    return UzumDiscoveryConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class UzumDiscovery(UzumPublicPilot):
    def __init__(self, config: UzumDiscoveryConfig, *, was_delivered, clock=time.time, **kwargs):
        super().__init__(config, **kwargs)
        self.was_delivered, self.clock = was_delivered, clock
        self.path = config.state_dir / "discovery.json"
        self.state = {"version": 1, "details": {}}
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text(encoding="utf-8"))
                if (not isinstance(self.state, dict) or self.state.get("version") != 1
                        or not isinstance(self.state.get("details"), dict)):
                    raise ValueError("invalid state")
                last_attempt = self.state.get("last_attempt", 0)
                if not isinstance(last_attempt, (int, float)) or not math.isfinite(last_attempt):
                    raise ValueError("invalid timestamp")
                for job_id, entry in self.state["details"].items():
                    v = NormalizedVacancy(**entry["vacancy"])
                    if (canonical_uzum_url(v.url) != (job_id, v.url) or v.source != "uzum"
                            or v.external_id != job_id or v.content_completeness != "FULL"
                            or v.company != "Uzum" or not isinstance(v.title, str) or not v.title.strip()
                            or not isinstance(v.description, str) or len(v.description) < 100
                            or (v.location is not None and not isinstance(v.location, str))
                            or not isinstance(entry["checked_at"], (int, float)) or not math.isfinite(entry["checked_at"])):
                        raise ValueError("invalid identity")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise ValueError("invalid Uzum discovery state") from exc

    def _inspect(self, card):
        return relevant_title(card["title"]) and not self.was_delivered(canonical_uzum_url(card["url"])[0])

    def _detail(self, client, card):
        job_id = canonical_uzum_url(card["url"])[0]
        signature = [card["title"], card.get("metadata", "")]
        cached = self.state["details"].get(job_id)
        if (cached and cached.get("card") == signature
                and 0 <= self.clock() - cached["checked_at"] < self.config.detail_ttl_seconds):
            self.diagnostics["detail_cache_hits"] += 1
            return NormalizedVacancy(**cached["vacancy"])
        vacancy = super()._detail(client, card)
        if vacancy is not None:
            self.state["details"][job_id] = {"card": signature, "checked_at": self.clock(), "vacancy": asdict(vacancy)}
        return vacancy

    def collect(self):
        now = self.clock()
        if now - self.state.get("last_attempt", -float("inf")) < self.config.interval_seconds:
            return []
        self.state["last_attempt"] = now
        try:
            result = self.run()
            if result["error"]:
                raise ValueError("Uzum public listing unavailable")
            vacancies = [NormalizedVacancy(**row["vacancy"]) for row in result["details"] if not row["domain_exclusion"]]
            self.log(f"Uzum discovery: emitted={len(vacancies)} domain_excluded={len(result['details']) - len(vacancies)}")
            return vacancies
        finally:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.path)
