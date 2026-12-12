# Phase 3: project context and team capacity

Phase 3 adds the **Project & team** view: project profiles, requirements, declared team skills/calendars, task effort ranges/dependencies, and daily cross-project capacity reservations. It provides inputs for later AI planning; it does not generate implementation plans or assign developers automatically.

## Working model

- Project profiles hold client/goals/users, product type, architecture, stack, constraints, priority and dated target milestones. A target date is not a committed delivery date.
- Requirements retain outcome, acceptance conditions, assumptions, open questions, scope status, client-requested date and optional saved-meeting link. Requirement dependencies must reference this project and stay acyclic. Archive rather than delete requirements.
- Team profiles are workspace-specific. Skills/experience are declared, not performance rankings. A calendar must be explicitly saved. Unsaved calendars return unknown capacity, not 40 default hours. Seven daily minute budgets run Monday through Sunday; full-day leave replaces that day's budget with zero.
- Estimates hold remaining minimum/maximum minutes, skill/role needs, rationale, prerequisite tasks, author and update time. Missing estimates are unknown work; estimates older than seven days are flagged for review. Done tasks do not contribute to remaining workload. Dependencies are project-local and acyclic. Remove references before deleting a prerequisite task.
- Admins maintain project reservations per member and local date. A reservation is a project time budget, independent of task effort. Replacing it updates the same record; zero releases it while retaining a version tombstone. Reassignment of a task does not automatically move approved project reservations.
- Capacity sums working budgets less leave, then subtracts each project's reservations once. It exposes negative daily balances instead of hiding overbooking. Known remaining task effort is reported separately by project and is not subtracted again. All unfinished tasks count regardless of deadline: there is no inferred task schedule. Unassigned tasks, unknown estimates and stale data remain visible. Unreserved hours are **not** proof that a deadline is feasible.
- Date ranges are inclusive and interpreted in each member's local calendar, rather than one shared UTC interval. This is a daily effort-budget view, not a time-of-day scheduler or meeting-conflict calendar. DST does not turn an eight-hour work budget into seven or nine hours.

## Permissions and consistency

Existing workspace-wide access applies: all members can read all project context and workspace workload; there are no per-client/project ACLs. Admins and Members edit context, requirements and task estimates. Admins edit any planning profile and reservations. Members edit their own profile/calendar; Viewers are read-only. Every write checks membership and CSRF and acquires the same workspace write lock used for membership changes.

PUT writes require the observed `version` (zero creates); stale edits return 409. Requirement creation uses a client-generated UUID so retries cannot create a second requirement accidentally. Conflicts require explicit refresh; no silent overwrite. Removing a member cascades their planning profile, leave and reservations. Estimates retain the original author if the person merely leaves the workspace; only user deletion clears the author FK.

Structured JSON columns retain bounded typed document fields. Membership, project and task ownership use relational foreign keys. API validation checks reference scope and graph validity. Limits: 200 requirements per project, 500 tasks per project planning view, 30 skills/stack tags, 30 milestones, 50 dependencies, 366 leave dates per saved profile, and a 1–62 day capacity query. Existing body/rate limits still apply. These are bounds, not measured scalability claims.

## API

All routes require a session; writes also require Origin and CSRF headers.

| Route | Method | Purpose |
|---|---|---|
| `/api/projects/{project}/context` | GET / PUT | Versioned project profile |
| `/api/projects/{project}/requirements` | GET | Bounded requirement register |
| `/api/projects/{project}/requirements/{uuid}` | PUT | Create/update versioned requirement |
| `/api/projects/{project}/estimates` | GET | Tasks with estimates, including unknowns |
| `/api/projects/{project}/estimates/{task}` | PUT | Versioned remaining effort and dependencies |
| `/api/workspaces/{workspace}/planning-team` | GET | Workspace team planning profiles |
| `/api/workspaces/{workspace}/planning-team/{user}` | PUT | Versioned profile/calendar and leave |
| `/api/workspaces/{workspace}/capacity?start=YYYY-MM-DD&end=YYYY-MM-DD` | GET | Daily capacity, reservations and outstanding workload |
| `/api/workspaces/{workspace}/reservations/{user}/{project}/{day}` | PUT | Admin sets versioned daily project reservation |

## Migration and verification

Migration `0003_planning` adds six tables without changing existing task/meeting records. The matching app expects this revision. Apply `python -m alembic upgrade head` before starting the release, following the existing Render release setup. No production migration has been run by this implementation. Downgrading drops Phase 3 planning data; do not use it as a routine rollback.

Tests exercise scope/roles, version conflicts, invalid calendars, full-day leave, cross-project overbooking, estimate freshness, unknown workload, graph cycles, reservation replacement and Phase 2 source/proposal/task preservation. CI runs PostgreSQL lock tests. The browser smoke adds context, requirements, team calendar, estimates, reservations, capacity and mobile layout to the existing Phase 1–2 flow.

## Connected meeting intake: initial discovery

Documentation checked December 12, 2026. Google Meet exposes generated transcript resources and entries to authorized owners/participants; transcript production must be configured before the conference ends, and API entries expire after 30 days. A future intake worker must handle absent/delayed transcripts, permissions, pagination and prompt retrieval. This supports investigating native transcript import, not a promise that any meeting can be captured. See [Google Meet artifacts](https://developers.google.com/workspace/meet/api/guides/artifacts).

The [Zoom Meeting API reference](https://developers.zoom.us/docs/api/rest/reference/zoom-api/methods/) was reachable, but the retrieved page did not expose the recording endpoint's permission/eligibility details. Zoom feasibility remains unverified rather than assumed. Before implementing either integration, test supported and unsupported account cases, inspect current OAuth scopes/review requirements, design token/retention controls and map meetings to projects. Existing Google sign-in grants no meeting-data access. No connector, background intake or joining agent is implemented here.
