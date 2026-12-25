# Phase 5A: capacity-aware allocation

Status: the first increment implements **read-only owner/date previews** on a separate branch based on Phase 4. It is not deployed. Approval, persisted task-level reservations and reassignment are not implemented in this increment.

## What a delivery lead can do

Open **Team allocation**, choose up to 40 project tasks and a 1–62 day window, then compare upper- and lower-effort scenarios. Each recommendation shows a teammate, working dates, timezone, daily effort, candidate alternatives and reasons for rejection. No model call is required; the feature works with reviewed estimates even when AI is disabled.

For example, a frontend task needs 12–16 hours. X has four hours left after another project's work; Y has 40. If both have the required skills and role, the upper-effort scenario proposes Y and explains X's shortfall. A prerequisite that cannot be scheduled still blocks that task.

```mermaid
flowchart LR
    T[Selected tasks and effort ranges] --> S[Deterministic scenario builder]
    C[Skills, calendar and leave] --> S
    W[Cross-project work and reservations] --> S
    D[Dependencies and task deadlines] --> S
    S --> P[Owner and date preview with alternatives]
    P --> R[Lead reviews constraints]
```

## Scheduling rules

- Match the declared delivery role and every required skill using trimmed, case-insensitive equality. There is no semantic skill inference or employee score. Viewers are excluded as proposed assignees; workspace members can inspect previews under the existing workspace-wide project access model.
- Missing calendars, missing estimates on assigned unfinished work, or estimates older than seven days prevent a confident recommendation for that member. Selected tasks also need a fresh estimate and at least a required role or skill.
- Deduct leave and all project reservations within the window. Hold other unfinished assigned work at its upper estimate, regardless of its deadline. Reservations for the same person/project cover that workload once; only the remainder becomes an additional hold. Excess reservations stay busy. This assumes project reservations are a budget for that project's unfinished work, not additional unrelated work.
- Unassigned tasks outside the selection are reported as unstaf\ufefffed work. Their eventual staffing is not invented or deducted from an arbitrary person. Named owners, existing assignments, in-progress work and completed tasks remain unchanged.
- Schedule prerequisites first, then priority and stable task ID. Each new task consumes the simulated remaining daily capacity. Choose the eligible candidate with the earliest completion boundary, with stable tie-breaking. This is a bounded greedy heuristic, not an optimizer; failure to find a fit is not proof no better arrangement exists.
- A dependent task starts only on a local calendar day whose UTC start is after the predecessor's final local day ends. This is conservative for different timezones and does not assume same-day handoffs. An unfinished prerequisite outside the preview has no inferred completion date and blocks dependent work.
- Respect existing ISO `YYYY-MM-DD` deadlines and the selected end date. Ambiguous deadline wording needs clarification. Dates refer to member-local calendar days; working hours are daily budgets, not hour-by-hour availability. No exact meeting times or intraday guarantees are inferred.
- Recalculate lower- and upper-effort scenarios independently. They can recommend different people. Neither scenario is a probability, an approved deadline or a reservation.

The API bounds input to 40 selected tasks, 2,000 workspace tasks, 20,000 window reservations and 62 days. It uses existing authentication, CSRF, tenant checks and request limits. It does not return other projects' task descriptions. Previews are advisory reads and may become stale as users update records; they cannot be submitted as approvals.

## Remaining Phase 5A work

1. Add a versioned allocation proposal and task-level reservation ledger with approval actors, timestamps and cancellation history.
2. Publish approved assignments and reservations atomically under the workspace lock. Recheck task, profile, estimate, membership and capacity versions. Reject conflicting concurrent approvals and retry safely without duplicate reservations.
3. Integrate approved task reservations into the capacity view without double counting aggregate project budgets. Reconcile completion, changed estimates, manual task edits and member removal explicitly.
4. Support lead-selected alternatives, locked commitments and approved staffing/scope/deadline comparisons. Do not automatically move existing work.
5. Evaluate the heuristic on representative team plans and exercise live browser approval/recovery flows before releasing staffing commitments.

These remaining operations are intentionally absent from the preview API. There is no endpoint that changes assignments based on a stale preview.
