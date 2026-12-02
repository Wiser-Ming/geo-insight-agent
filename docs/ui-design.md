# Workspace guide

[Overview](../README.md) · [Agent workflow](agent-workflow.md) · [Configuration](configuration.md)

The workspace presents a research task as a conversation with inspectable work products. Users can follow progress in the main thread, read the final answer and open detailed content or evidence when needed.

![Research workspace example](../assets/screenshots/workspace.png)

*Example interface with bundled demonstration data.*

## Start from the bottom composer

Enter the business question and choose the collection platform, question count and rounds. Model and spending information remain close to the input so the research settings and cost context can be understood together.

A focused goal helps the agent build useful questions: specify the service, region and decision you want to investigate, such as a recommendation query or a content opportunity.

## Follow the research thread

The central thread shows stage updates for collection, public research, knowledge retrieval, strategy review and delivery. Updates come from persisted run events.

The final answer organizes the findings, actions and deliverables. Detailed material is opened from the relevant result rather than requiring the user to scan every internal record.

## Read artifacts in context

The artifact workspace presents longer work products alongside the research thread:

| Artifact | What to inspect |
| --- | --- |
| Business research | Target rationale, source facts and remaining gaps |
| Professional methods | Original passages, applicability and source locations |
| Strategy | Steps, prerequisites, responsible roles, channels and acceptance criteria |
| Article | Complete text and supporting strategy |
| Website proposal | Captured-page context and original/proposed content |
| Retest plan | Frozen questions and comparison conditions |

The pane can be collapsed to return focus to the research answer.

## Open evidence from a claim

Evidence detail connects the displayed conclusion to an observation, page passage, metric snapshot or knowledge source. The user can check the supporting original without losing the current research context.

Raw captures are supporting records. The main workspace emphasizes business findings and user decisions rather than file-system details.

## Refine an article or website proposal

Choose the specific artifact and enter a concrete change request. The system uses the run's approved strategies, evidence and remaining budget to create a new saved version. Earlier versions and other deliverables remain available.

The interface shows pending work and errors and prevents duplicate revision submissions while an edit is running.

## Complete browser verification

If collection needs a CAPTCHA, sampling pauses and the workspace provides a handoff. Open the actual collection browser, complete the challenge with the mouse and enter “已验证” in the workspace. Collection resumes after the browser state is checked.

## Return to previous research

Research history lets users reopen saved tasks and reports. Saved-report actions expose methods, articles, website proposals and retest arrangements without starting collection again.

The layout supports desktop and narrow screens, with readable content, labeled controls, visible keyboard focus and reduced-motion behavior.
