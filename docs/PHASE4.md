# Phase 4: delivery planning and Google Meet intake

Status: implemented on the Phase 4 review branch. Not merged or deployed by this work. Live Gemini output and live Google consent/transcript access remain release gates; automated provider tests use mocks. The integration has not been verified with an eligible real meeting account.

## Product workflow

1. Configure project context and team information from Phase 3.
2. Choose a retained meeting or enter a client brief as a fallback. Select existing requirements to supply context when relevant. Connected Meet mappings can supply the source and create a draft automatically.
3. Queue requirements analysis. The background worker proposes client outcomes, acceptance conditions, source quotes or explicitly derived requirements, assumptions, and targeted questions.
4. Contributors edit the draft; a workspace Admin answers blocking questions, confirms acceptance conditions and acknowledges assumptions before approving requirements.
5. The worker proposes engineering tasks with role/skill needs, acceptance criteria, prerequisites and provisional effort ranges. New technical uncertainties remain review questions. Mechanical requirement coverage is displayed; it does not prove semantic completeness.
6. Review/edit/remove/add work. Save edits before approval. An Admin publishes the reviewed plan atomically into unassigned tasks and Phase 3 estimates/dependencies. No people or deadlines are invented. Task cards link back to the plan.
7. Read previous revision snapshots and approval actors/times. Published plans cannot be edited. Publication retries return the same decision and never re-create deleted tasks.

```mermaid
flowchart LR
    Meet[Mapped Google Meet link] --> Intake[Worker retrieves available transcript]
    Brief[Client brief fallback] --> Draft[Saved plan draft]
    Intake --> Draft
    Draft --> Requirements[Requirements and clarification questions]
    Requirements --> Lead[Admin reviews requirements]
    Lead --> Technical[Derived engineering plan]
    Technical --> Review[Review coverage, assumptions and estimates]
    Review --> Publish[Publish tasks and dependency estimates]
```

These are separate new-work plans. The planner does not reconcile a new meeting against existing tasks, automatically register or modify Phase 3 requirements, update an existing commitment, or assign a developer. Its requirements live in the versioned plan and remain traceable there. Existing project requirements and abbreviated task summaries can supply context; overlap detection is not guaranteed. Requirement-changing revisions require a new plan rather than silently altering previously approved scope. Semantic reconciliation and staffing remain future phases.

## Durable execution and consistency

- PostgreSQL stores queued/running state, stage, attempt, lease, immutable source/context snapshot and revision history. No Redis or external bot vendor is needed.
- Run `python scripts/delivery_worker.py` as a separate long-running process with the same DB, provider and integration configuration as the web app. `--once` processes at most one plan job and one due meeting mapping, then exits. It is not an HTTP request worker.
- Plan jobs have a 180-second lease and six attempts per stage. A process crash permits lease-expiry recovery; the version/lease prevents an old completion overwriting a newer result. Failure requires an explicit retry. Cancellation invalidates the in-flight result; it cannot recall a provider request already sent or its cost.
- Each actual plan attempt uses the existing per-user/workspace AI quotas and per-process concurrency bound. One Gemini request is made per claimed stage attempt, with a 20-second HTTP timeout, no automatic function calling and at most 16,384 output tokens. A plan may need several attempts; quotas are not billing limits.
- Workspace locks serialize edits/publication with member removal. Transactions/connections are released during external calls. Membership, required Admin approval role and source/context versions are checked again before saving.
- A context fingerprint covers project-profile version, selected requirement versions and existing task descriptions/status/assignments/deadlines. Context changes block further generation/approval/publication and retain the old draft for comparison; the user creates a fresh plan. This favors explicit review over silent reuse of stale assumptions.
- Publication creates tasks, their plan attribution, estimates and task dependencies in one transaction. A unique `(delivery_plan_id, plan_item_key)` guard protects against duplicate task creation. Deleted published tasks do not get re-created on replay. Requested effort remains an estimate, not a capacity reservation.
- Queue/poll indexes support background scans. No measured throughput or deadline-prediction accuracy is claimed. Load tests, provider evaluation and cost targets remain necessary before wider launch.

## Google Meet connection

This is native artifact retrieval, not an agent joining or recording a meeting. It uses generated transcript entries through the Meet REST API. A transcript must exist and the connected account must have access. Meetings without available transcripts remain Waiting; failures, expired permissions and processing limits appear as Needs attention.

Operator configuration (keep all values in the deployment secret store):

| Variable | Purpose |
|---|---|
| `MEET_ENABLED=true` | Enable the optional connector |
| `MEET_GOOGLE_CLIENT_ID` | Separate OAuth web client for Meet access |
| `MEET_GOOGLE_CLIENT_SECRET` | That client's secret |
| `INTEGRATION_ENCRYPTION_KEY` | Fernet key for stored offline grants; securely back up and retain it |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `AI_ENABLED` | Existing AI configuration, shared with the worker |

Enable the Google Meet API for the integration's Google Cloud project. Register this exact authorized redirect URI: `https://YOUR_DOMAIN/api/integrations/meet/callback`. Request `openid email` plus `https://www.googleapis.com/auth/meetings.space.readonly`; Calendar and Drive scopes are not requested. Configure consent-screen/test-user and production verification requirements for the actual account/audience before release. Use the same Google identity as TaskIQ sign-in. Existing sign-in credentials/scopes remain separate.

Connection flow is initiated by a CSRF-protected POST. The one-use consent record binds PKCE, nonce, workspace, user and the current session. Callback checks the signed Google identity, exact session, granted Meet scope and offline refresh grant. Refresh tokens are encrypted at rest with Fernet and are never returned to the browser. The worker obtains short-lived access tokens in memory. Application logs omit provider payloads, tokens and source content; retain the existing proxy callback-query sanitization.

After connecting, map a Meet code/link to a project and choose an import start date within the last 30 days. This grants explicit sharing of that meeting series' available content with the workspace. A workspace cannot simultaneously map the same meeting code to different projects. Existing conflicting mappings are not silently reassigned. Stopped mappings retain attribution and their original date range; reconnect/re-enable retains that mapping rather than importing into a different project.

The worker polls a mapping every five minutes, imports at most one complete unseen transcript per pass, then checks again after 15 seconds when it imported one. Failures back off 15 minutes. Stable transcript resource names and deterministic meeting IDs prevent duplicate sources/plans. Imported sources are immutable; a later edited transcript is not silently substituted. Each separate generated transcript is a separate source/draft, not a merged multi-session meeting. If AI is disabled, imports still create Draft plans without provider calls.

Stopping a mapping or disconnecting prevents in-flight imports from committing through a lease/connection-generation check. Disconnect removes the local grant immediately and attempts remote revocation. Previous imports/plans/tasks remain project records; they are not silently deleted. Google revocation can affect other grants for the same account/client, so other workspace connections may require reconnection. Source/plan deletion remains operator-assisted; provide retention/deletion operations before promising self-service deletion or unrestricted ingestion.

## Bounds and current limitations

- Plan/Meet source cap: 100,000 characters; plain-text brief requests also remain subject to the existing 128 KiB JSON byte limit. Large Unicode briefs may hit the byte limit first.
- Phase 2 manual meeting entry/action extraction retains its 20,000-character limit. Larger imported sources can be read and used in Delivery planner; the older action extractor rejects them explicitly.
- Context payload cap: 100,000 serialized bytes; at most 20 selected existing requirements and 500 existing task summaries. Summaries include only the first 200 characters of each existing task description; this is context, not full semantic duplicate detection.
- Up to 20 plan requirements, 40 engineering tasks, 40 questions and 40 assumptions. Invalid references, graph cycles, fabricated quotes and reversed effort ranges fail validation. A quote match is evidence for human review, not proof every generated field is correct.
- Up to 100 plans/project, 100 mappings/workspace, 200 retained meeting sources/project and 500/workspace. Limits block additional imports rather than deleting evidence. History lists metadata for up to 200 revisions; one snapshot is read separately.
- Meet calls use fixed HTTPS hosts, bounded timeouts and bounded pagination. More pages, oversized sources, or empty text fail without partial import. Speaker resource labels are retained; names/diarization are not guessed. A problematic transcript may need operator attention before later content can be processed.
- No calendar discovery, webhooks, live capture, transcription service, meeting attendance, automatic staff assignment, cross-workspace scheduling or autonomous code execution. Reusable Meet links are mapped once; the user does not paste each transcript.

## Migration, worker and release

Migration `0004_delivery` adds delivery plans/revisions, Meet consent/connections/mappings/imports, indexes and nullable task provenance fields. Existing Phase 1–3 records are preserved. The matching web app and worker require this revision. Apply migrations before starting the matching processes. Downgrade removes Phase 4 records and task provenance; it is not a routine rollback strategy.

The optional `RUN_DELIVERY_WORKER=true` prototype mode supervises a worker alongside one web process on the existing instance; see PHASE4_RELEASE.md. No paid worker service is created. Processing pauses during free-host sleep. Before enabling the release:

1. Confirm staging/production DB backup and the migration/startup release procedure.
2. Configure an available Gemini model, run authorized live planning on a representative brief, and review output quality/cost. Do not assume mocked tests prove model availability or useful engineering breakdowns.
3. Configure the separate Meet OAuth client, encryption key and intended consent audience. Test successful consent, another-account rejection, absent transcripts, expired/revoked permissions and an eligible real meeting import.
4. Deploy the worker with a bounded process count and shutdown handling, either in the explicit shared prototype mode or on separate compute. It honors SIGTERM/SIGINT, completes the current bounded work where possible, and stops claiming work. Forced termination is recovered through leases; no process-local background thread is relied on for durability.
5. Verify source → requirements review → technical review → publication → task/estimate links on the deployed app. Monitor queue age, Needs attention states, provider spend, latency and database pressure before inviting more teams.

## Evidence and evaluation

Official references checked during implementation:

- [Meet authorization and scopes](https://developers.google.com/workspace/meet/api/guides/authenticate-authorize)
- [Conference records filtering](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords/list)
- [Transcript listing](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts/list)
- [Transcript entry pagination and scope](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts.entries/list)
- [Google offline OAuth flow](https://developers.google.com/identity/protocols/oauth2/web-server#offline)
- [Gemini structured outputs](https://ai.google.dev/gemini-api/docs/structured-output)

Automated tests use real migrations, sessions/CSRF and DB locks with mocked provider boundaries. An SDK test exercises real schema serialization without a paid request. Browser QA seeds a review-ready model result directly into its temporary DB, then exercises editing/publication/history/provenance and feature gates. Live inference/consent and transcript availability are not covered by those tests. Evaluate representative briefs for requirement coverage, unsupported assumptions, unnecessary work, review corrections and planning time before claiming product quality.
