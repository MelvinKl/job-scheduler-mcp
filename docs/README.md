# Architecture Documentation — arc42

This directory holds the arc42 architecture documentation for the job-scheduler-mcp. Each arc42 chapter is one file.

| # | File | Chapter |
|---|---|---|
| 0 | [01-introduction-and-goals.md](01-introduction-and-goals.md) | Introduction and Goals |
| 1 | [02-constraints-and-context.md](02-constraints-and-context.md) | Constraints and Context |
| 2 | [03-system-context.md](03-system-context.md) | System Context & Scope |
| 3 | [04-solution-strategy.md](04-solution-strategy.md) | Solution Strategy |
| 4 | [05-building-block-view.md](05-building-block-view.md) | Building Block View |
| 5 | [06-runtime-view.md](06-runtime-view.md) | Runtime View |
| 6 | [07-deployment-view.md](07-deployment-view.md) | Deployment View |
| 7 | [08-crosscutting-concepts.md](08-crosscutting-concepts.md) | Crosscutting Concepts |
| 8 | [09-architecture-decisions.md](09-architecture-decisions.md) | Architecture Decisions |
| 9 | [10-quality-requirements.md](10-quality-requirements.md) | Quality Requirements |
| 10 | [11-risks-and-technical-debt.md](11-risks-and-technical-debt.md) | Risks & Technical Debt |
| 11 | [12-glossary.md](12-glossary.md) | Glossary |

Cross-references:
- The **requirements** this architecture satisfies live in [`../requirements/`](../requirements/) (gherkin, linked to tests via `@pytest.mark.req("REQ-NN")`).
- The **design source-of-truth** is [`../PLAN.md`](../PLAN.md) (ticket board JSM-0…JSM-11).
- Operational references: `README.md` (quickstart), `chart/values.yaml` (chart reference), `.env.example` (full config reference).
