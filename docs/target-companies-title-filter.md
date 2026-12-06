# Target Companies title prefilter

`app/company_watch/prefilter.py` decides, from the job title only, which listings reach paid
analysis. Order of checks (first decisive rule wins):

1. **Seniority above target**: titles with Staff/Principal markers are rejected. "Member of
   Technical Staff" is a job title, not the Staff level: the phrase is ignored here and in
   `classify_seniority`, which judges the remaining words (e.g. "Senior Member of Technical Staff"
   is SENIOR; a bare MTS title is UNKNOWN).
2. **Exclusions**: the built-in list plus each employer's `exclude_title_keywords`. The words
   `support`, `finance`, `people`, `marketing`, `hr`, `talent` and `legal` are contextual: they
   reject a title only when it lacks an engineering occupation ("software/backend/platform/
   application/full-stack/Java/Kotlin/AI engineer or developer") or names the occupation itself
   ("Technical Support", "Support Engineer", "Finance Analyst", "People Business Partner").
   "Software Engineer, Finance Platform" and "Backend Engineer, Customer Support Platform" pass;
   "Technical Support Engineer", "Sales Engineer" and "Finance Analyst" do not.
3. **Employer include keywords** (`role_title_keywords`, or `role_keywords`); an empty list accepts all.
4. **Recall families** (added for every employer, after its own excludes; title census 2026-12-07):
   Software Developer; Software Development Engineer (not "in Test"); Application Developer/Engineer;
   Product Engineer; Member of Technical Staff; titles whose job noun is just "Engineer" with optional
   seniority, level and team ("Senior Engineer - Payments Platform", "Engineer II"); applied-AI
   engineers (AI, Applied AI, LLM, GenAI/Generative AI, Agentic, AI Agent(s)/Agents, AI Automation,
   AI Application, AI Integration, AI Product). A family never admits Lead titles or titles naming
   research/science/ML/data engineering, security, hardware/embedded, mobile/front-end/QA, SRE/
   DevOps/network, or customer-facing work (solutions, implementation, forward-deployed, customer,
   field, sales, support, professional services, partner, advocate, Salesforce/Workday-type admin).
   There is no generic "Engineer" substring match.
5. **API/Integration Engineer/Developer** titles need description evidence: at least three
   backend-integration terms (REST, APIs, microservices, Kafka, messaging, event-driven, gRPC, SOAP,
   middleware, Java, Spring, webhooks, ...) and at most one customer-facing term (onboarding
   customers, escalations, troubleshooting, pre-/post-sales, professional services, go-live, account
   managers, ...). A title-only probe (no description yet) is admitted provisionally and decided
   again on the full vacancy: Greenhouse re-checks after converting the description;
   SmartRecruiters re-checks after the detail fetch; Ashby, Lever and Datacom have the description
   at the first check. No additional HTTP requests are made.

Downstream technical matching, seniority, geography and domain policies are unchanged.
