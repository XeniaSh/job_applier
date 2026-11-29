# Datacom NZ discovery — 2026-11-29

Follow-up to the NZ audit and the Datacom findings in
`docs/discovery-expansion-analysis-2026-11-26.md`.

## Access and bounded pilot

One read-only GET to `https://www.workable.com/api/accounts/datacom1?details=true`
returned HTTP 200, JSON, about 1.09 MB, redirected to
`https://apply.workable.com/api/v1/widget/accounts/datacom1?details=true`.
Workable [documents this public endpoint](https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page)
for published jobs with descriptions. No account, employer token, private SPI
API, browser, detail request or access workaround was needed. This establishes
current availability, not unlimited access or an SLA; no public-endpoint numeric
quota was established from that documentation.

The `jobs` array contains **181 location rows / 72 distinct shortcodes**;
**76 rows / 34 distinct shortcodes** include NZ. Titles of the 34 NZ identities
were screened; full descriptions of five developer/Java identities were reviewed.
Location variants had identical titles/descriptions. No current Kotlin-specific
or backend AI integration opening was found; AI-assisted coding is not equivalent
to developing backend AI integrations.

| Vacancy | Technical/seniority evidence | Employment and visa-route evidence |
| --- | --- | --- |
| [Java / MuleSoft Developer — 60D9E0EE22](https://apply.workable.com/datacom1/j/60D9E0EE22/) | Experienced Java/Spring/Spring Boot **and** strong MuleSoft/CloudHub; APIs/integration. Not a Java-only match. Auckland/Wellington/Christchurch. | Six-month contract, competitive daily rate, despite `Full-time` feed label. Strong contractor signal; employee versus independent status and sponsorship unstated. No confirmed employee visa route. |
| [Senior Developer — Application Integration — 73C0CC240E](https://apply.workable.com/datacom1/j/73C0CC240E/) | Senior Java/Spring Boot/APIs plus integration/API-management platform experience (several alternatives), CI/CD, containers/testing. AWS/Azure and Kafka-like technologies advantageous. | Twelve-month contract; **must already be based in Auckland**. Feed says `Full-time`, but contract-of-employment versus contract-for-services is unconfirmed. Duration is not sponsorship evidence. |
| [Senior Developer .NET C# — 7D27AA01B4](https://apply.workable.com/datacom1/j/7D27AA01B4/) | Tauranga, 5+ years, production software, cloud/DevOps/databases/APIs. Body accepts one or more ecosystems including Java despite .NET title; check actual project stack. AI coding tools required; agentic workflows optional. | Full-time with employee-style benefits; **permanent versus fixed-term is not stated**. Neither visa support nor an existing legal-work-rights condition is stated. Conditional employee-role lead, not confirmed sponsorship. |
| [Technical Lead — Java/Spring — 4941E05B8F](https://apply.workable.com/datacom1/j/4941E05B8F/) | Technical leadership, Java/Spring/JPA, strong AWS and Node/Python. | Twelve-month contractor, must be Auckland-based. Excluded by Datacom's IC-focused title filter. |
| [Senior MuleSoft Developer — FFD4AA1854](https://apply.workable.com/datacom1/j/FFD4AA1854/) | Deep Anypoint/MUnit/API-led integration and MuleSoft certification. | Six-month rolling contract, Auckland/Melbourne, ASAP. No confirmed visa support; not admitted by the Java/backend title filter. |

No suitable backend opening was explicitly confirmed as permanent employment or
fixed-term employee employment. In particular, a six/twelve-month **contract**
must not silently become a fixed-term employee role. NZ/Auckland presence is
separate from legal authorization and employer willingness to support a visa.

INZ's [AEWV requirements](https://www.immigration.govt.nz/visas/accredited-employer-work-visa/)
require an eligible employee job offer, at least 30 guaranteed weekly hours,
an accredited employer and an approved job check; self-employed work is excluded.
A genuine fixed-term employee offer may be assessable, but the term alone does
not establish eligibility. For these contracts, obtain confirmation of the legal
employer, employee agreement versus independent services, hours, location and
role-specific visa/job-check support before treating them as an employment route.
No alternative visa route was established. Accreditation alone is not sponsorship.
Technically suitable roles with genuinely unresolved facts remain CHECK_MANUALLY;
the pilot does not establish technical scores or personal eligibility.

## Minimal integration and activation

`DatacomTargetWatcher` fetches only the approved Datacom public account, once per
normal Target Companies cycle: no retries/detail fetches, 20-second HTTP timeout,
at most three redirects, 5 MB and 1,000 rows. Access/format/size errors are isolated
and sanitized. Only NZ-bearing identities are emitted. Shortcode-based identity
`target_company:workable:datacom1` merges all advertised locations deterministically;
conflicting/missing title or description data fails closed. Full descriptions and
contract caveats reach the existing analyzer; `Full-time` never proves permanence.

One employer config entry and `DATACOM_DISCOVERY_ENABLED=false` reuse existing
Target Companies analysis cache, selection limits, dedup/history, resume selection
and Telegram delivery. Saved-feed replay produces **three** NZ review identities
(the first three table rows); assuming a technically suitable decision, existing
feasibility/recommendation logic keeps all three CHECK_MANUALLY with sponsorship
unknown. No shared scoring/eligibility rules changed. No source-specific visa
approval or blanket rejection of contracts was added.

Cards support Get resume / Other profile, Applied, Skip and Open vacancy through
existing handlers. No Workable Prepare/autofill adapter exists; Prepare buttons
are absent and forged Prepare callbacks are blocked before application work.

After installing the commit, opt in with `DATACOM_DISCOVERY_ENABLED=true` in the
normal private environment, retain the existing Target Companies chat setting,
private resume configuration and `RESUME_PROFILES_PATH`, then restart normally.
No new credentials, cache reset, history migration or forced replay is needed.
Production activation, real analysis and Telegram delivery were not performed.

Focused tests cover public redirects/errors/bounds, NZ selection and location
dedup, contract classification, default-off runtime, shared cache/delivery retry,
no duplicate sends, unknown sponsorship/manual cards, resume retrieval/menu and
blocked Prepare. Existing Target Companies and registry retrieval regressions
are included; no full-suite run. **170 focused tests passed** on an isolated
archive of main `c38c34f630a180661c4e42f1381524026eaeff80`; Ruff and whitespace
checks passed. One existing worker-fixture test was excluded from that run;
it passes with the same missing-resume warning on unchanged main. The standalone
patch applies cleanly without changing the main checkout or refs.
