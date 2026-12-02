# Measurement and retesting

[Overview](../README.md) · [Workflow](agent-workflow.md) · [Evidence lineage](evidence-lineage.md)

GEO measurement connects a defined set of AI observations with an implementation decision. The report preserves the baseline so teams can distinguish observed visibility, content quality and subsequent business outcomes.

## Define the research scope

Before collecting a baseline, identify the service or topic, region, platform, question set, intent groups, rounds and observation window. Keep the exact submitted wording.

Recommendation questions measure how businesses appear in a recommendation context. Knowledge questions investigate informational needs and intent coverage. Their results remain separately interpretable.

## Read the metrics

| Measure | What it describes | What to inspect |
| --- | --- | --- |
| Brand mention | Whether the entity is present in the eligible recommendation observations | Matched evidence and denominator members |
| Recommendation | Whether the entity is explicitly recommended | Stance, quote and extraction review |
| Top 1 / Top 3 | Supported rank position where the answer permits ranking | Rank evidence and the same recommendation population |
| Intent coverage | Which relevant intents have observed entity support | Intent groups and unknown members |
| Reference-panel appearance | A page or domain visible in the source panel | Panel state and eligible member set |
| Inline citation | A page or domain linked from the answer text | Inline markers, resolved targets and member set |
| Knowledge-intent coverage | Which planned knowledge intents have eligible observations | Knowledge question groups and collected members |

For a fully reviewed rate, the calculation is matched numerator members divided by eligible denominator members. Every rate retains its own member lists; use those lists rather than substituting a convenient count of planned questions.

## Review coverage and incomplete evidence

A metric can be calculated, pending review or without data. Unknown members remain explicit.

When review is incomplete, a preview can summarize reviewed members, but it is not the final full-population value. Do not interpret an unchecked extraction as proof that a brand was absent. Duplicate and ineligible captures are tracked separately from the accepted population.

Citation display states also matter. A missing or uninspected panel is different from a panel checked and found to contain no references.

## Separate three evaluation questions

| Question | Suitable evidence |
| --- | --- |
| What happened in the sampled AI answers? | Frozen questions, captured responses and metric snapshots |
| Is the proposed action supported and usable? | Business facts, applicable professional methods, review and execution criteria |
| Did implementation improve business outcomes? | Post-implementation observations and the business's own outcome data |

A well-supported article can be ready for professional review while its marketing effect remains unmeasured. Strategy quality and subsequent effectiveness are evaluated on different evidence.

## Before implementation

For each action, confirm the captured business facts, method scope, responsible role, prerequisites, publication conditions and acceptance criteria. Preserve the artifact revision that will be implemented.

For website changes, record the actual page and applied content. For external publishing, confirm account access, platform rules and the published URL once available. The research report does not itself establish that implementation occurred.

## Run a comparable retest

1. Retain the baseline question wording and intent groups.
2. Record which reviewed actions were implemented, where and when.
3. Reuse the platform, rounds and relevant observation settings.
4. Collect new independent answers under the retest plan.
5. Check extraction and citation evidence with the same definitions.
6. Compare numerator/denominator members, coverage and uncertainty alongside rate changes.
7. Relate visibility changes to business outcomes only where corresponding data is available.

Record material differences, such as platform changes, incomplete samples or changed questions. A small observed increase may reflect answer variability; repeated comparable observations provide a stronger basis for a decision.

## A practical handover

A measurement handover can include:

- The business question and frozen baseline plan.
- Key findings with inspectable observation and source references.
- The reviewed action list and exact content or website revision.
- Implementation ownership and publication conditions.
- The retest question set and metric definitions.
- Remaining evidence gaps and the next review date.

The goal is a repeatable decision process: observe, act on supported findings, preserve the implementation record and measure again.
