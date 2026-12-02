# Agent workflow

[Overview](../README.md) · [Architecture](architecture.md) · [Evidence lineage](evidence-lineage.md)

The workflow turns a business question into a report with explicit observations, source-backed diagnoses, professional methods and concrete deliverables. Stage events let the user follow progress while evidence references make each conclusion inspectable.

![Research workflow](../assets/diagrams/workflow.svg)

## Stage contracts

| Stage | Inputs | Main operations | Retained output |
| --- | --- | --- | --- |
| Goal and plan | User goal, platform, question count, rounds and budget | Interpret intent; generate independent questions; freeze conditions | Question plan and sampling slots |
| Collection | Frozen slots and authorized browser | Open independent sessions; submit; capture answer and visible references | Observations, raw digests and slot states |
| Statistics | Observations and extraction state | Identify candidates; track review coverage; compute scoped metrics | Metric snapshots with member sets |
| Research | Observed candidates, sources and gaps | Check identity, service evidence and relevant pages; select researchable target | Business facts, comparison context and gaps |
| Diagnosis | Metrics and captured business evidence | State specific supported problems | Diagnoses with business references |
| Method retrieval | Diagnosis and knowledge scope | Search methods and documents; read original passages | Knowledge records with source locations and applicability |
| Strategy and review | Diagnoses, facts and methods | Define actions; check scope, support and usefulness; revise failed items | Strategies and item-level review decisions |
| Delivery | Eligible strategies and source context | Generate article, page changes, channel conditions and retest plan | Artifact and report revisions |
| Follow-up | Saved report and selected artifact | Read saved sections or request an eligible scoped revision | Evidence details or a new saved version |

## Planning and collection

The sampling plan preserves the user's original goal and the actual questions submitted to the platform. Recommendation questions and knowledge questions remain separately identifiable.

A sampling slot is defined by its question and round. The collector records submission and capture state so a user can distinguish an unsubmitted question, an uncertain submission and a successfully imported answer. It does not infer success from the presence of a running process.

### Human verification

1. Detect that collection requires a browser challenge.
2. Pause sampling and save the handoff state.
3. Show the user how to reach the interactive browser.
4. Let the user complete verification with the mouse.
5. Accept “已验证” in the workspace.
6. Recheck the browser challenge and sampling conditions before continuing.

An account or session problem remains a collection state until resolved. It is not converted into a fabricated answer.

## Analytics and target research

Metrics keep their actual population, numerator and denominator members, intent group and review coverage. Unknown extraction results remain distinguishable from confirmed absence.

Public research validates what can reasonably be established from captured sources: business identity, website ownership signals, relevant services and page content. Candidate selection considers observed presence and a researchable opportunity. A visible competitor can serve as a comparison reference without being automatically selected as the target.

Unsuccessful searches and page reads remain recorded gaps. Business claims used by a diagnosis must bind to supporting source evidence.

## Knowledge-driven strategy

The strategy graph contains four main stages:

| Node | Responsibility |
| --- | --- |
| Diagnose | Describe a concrete business issue using scoped evidence |
| Retrieve | Construct issue-specific queries and verify original professional passages |
| Generate | Design actions with business references, methods, prerequisites and acceptance criteria |
| Review | Combine semantic critique with deterministic evidence and scope checks |

The loaded runtime Skill supplies the business requirements for each stage. Its version and digest remain part of the execution record.

### Bounded review loop

Review evaluates each strategy separately. Passing items are retained. Failed items can return to retrieval when method support is missing, or to generation when the action needs a supported rewrite. Business research and channel gaps are not resolved by repeatedly changing prose.

Retry and budget limits bound this loop. When a limit is reached, the workflow retains useful results and records the remaining issues. Eligibility for downstream content depends on the relevant review result, not merely on reaching the end of the graph.

## Deliverables and channel conditions

An article is grounded in an eligible content strategy and the run's business evidence. A website proposal references a captured page and the appropriate website strategy. Scoped edits retain page fields outside the requested change.

A publication plan separates owned properties from external channels. Source relevance, channel rules, account access and publication permission are separate facts. The system supplies actions and content for review; users control implementation.

Retest plans retain the baseline questions and membership needed to compare later observations under similar conditions.

## Follow-up and scoped revision

Saved-report follow-ups can open methods, article content, website proposals and retest arrangements without a new model call.

An article or website revision follows a narrower path:

1. Select the saved artifact and current report revision.
2. Supply a specific editing request.
3. Resolve the eligible strategy and original evidence within the run.
4. Reserve remaining run budget for the revision.
5. Generate and validate the new artifact.
6. Save a new artifact and report revision while retaining earlier versions.

An outdated report revision is rejected so concurrent changes cannot silently overwrite each other. The edit path reuses existing research rather than starting a new sampling campaign.

## Run states and recovery

| Condition | User-facing outcome |
| --- | --- |
| Browser verification required | Sampling pauses for manual action |
| Source or identity evidence missing | Research gap remains visible |
| Method evidence unavailable | Unsupported strategy remains ineligible |
| Review rejects an item | Targeted retrieval or rewrite, within limits |
| Budget cannot cover another request | Completed results are kept; paid work stops |
| A scoped edit fails | Earlier artifact/report versions remain available |

The workflow exposes stage summaries, evidence and decisions needed for oversight. It does not publish private model reasoning.
