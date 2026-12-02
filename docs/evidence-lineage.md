# Evidence lineage

[Overview](../README.md) · [Architecture](architecture.md) · [Workflow](agent-workflow.md)

A useful recommendation must be traceable in both directions: from a deliverable to its supporting sources, and from an observation to the decisions that used it. GEO Insight Agent records business and professional evidence separately, then connects them through diagnoses, strategies and versioned outputs.

![Conceptual evidence model](../assets/diagrams/lineage.svg)

This is a conceptual relationship view. Its entities describe the business model rather than a literal SQL schema.

## Evidence objects

| Object | What it establishes | Important context |
| --- | --- | --- |
| Sampling plan | What was intended to be measured | Exact questions, rounds, platform and conditions |
| Observation | What the platform visibly answered | Prompt, answer, time, reference state and raw digest |
| Extraction | Which candidates or claims were identified | Review state and unknown members |
| Metric snapshot | A computed result for a defined population | Numerator, denominator, member sets and question group |
| Public-page evidence | What a captured page contained | Source identity, original passage and capture status |
| Diagnosis | A supported business problem | Evidence references and scoped quotations |
| Knowledge record | A professional method or source passage | Source ID, chunk ID, quote, location, version and applicability |
| Strategy | Why a specific action is proposed | Diagnosis, business facts, methods and review decision |
| Artifact revision | The exact authored output | Strategy basis, content and revision identity |
| Report revision | The deliverables grouped for a run | References to saved artifact versions and retest arrangements |

## Two supporting paths

### Business evidence

A content or website recommendation can be traced through:

**Artifact → strategy → diagnosis → observation / metric / captured page**

This path answers why the action is relevant to the business. A platform mention supports the fact that the business appeared in that observation. A captured service page supports only the claims established by its content. Those are distinct claims even when they concern the same business.

### Professional method evidence

A recommendation can also be traced through:

**Artifact → strategy → knowledge record → original professional passage**

This path explains the method behind the action. A knowledge record preserves the source, original location, quotation and applicable conditions. A relevant passage still needs scope review before it can justify a strategy for a particular engine, industry or task.

## Metric populations and unknowns

A percentage without its population is difficult to interpret. Metric snapshots therefore retain the members used in the calculation and the associated question group.

Recommendation questions and knowledge questions are not combined into an unexplained denominator. Pending or unknown extraction results retain their state; they are not silently counted as confirmed absence. Review coverage accompanies the result so a user can understand what has actually been checked.

Citation evidence also keeps its display context. An inline citation and a page listed in a reference panel remain distinguishable observations.

## Quotations and source scope

Business diagnoses bind their quoted support to the corresponding source. Method evidence binds quotations to original knowledge chunks and versions. A search hit or title alone is not a substitute for the original passage.

Public sources can support different claim strengths:

| Source information | Appropriate interpretation |
| --- | --- |
| A business is named in a captured answer | It appeared in that observation |
| A page describes a particular service | The captured page supports that stated service claim |
| A platform lists a reference source | The source was visible in that reference context |
| A professional guide recommends a practice | The practice is stated within that guide's scope |
| A channel has a public submission page | Publication may be possible subject to its actual conditions |

The data model preserves the distinction between source facts, professional guidance and model judgment.

## References and revisions

References identify the project, object kind, identity and revision. Project scoping prevents a report from resolving unrelated evidence from another workspace.

Reports and artifacts retain earlier revisions. A scoped edit creates new content and a new report revision rather than replacing the original evidence. A review decision applies to the version being reviewed; changed content can require renewed approval.

Expected-report checks protect against stale edit requests. The saved reference set makes it possible to see which source and method versions supported a particular output.

## Integrity and exports

Raw content is stored with digests so later checks can verify original bytes. Exported bundles include manifests that identify their files and integrity hashes. Digests establish content identity; they do not establish that every claim in that content is true.

A handover can therefore include the report, selected artifacts, source references and the baseline/retest definition while retaining a consistent connection to the original research.

## Reviewing a recommendation

1. Open the proposed action, article passage or website change.
2. Inspect its linked strategy and diagnosis.
3. Check the metric members or public-page quotation behind the business claim.
4. Read the original method passage and its applicable conditions.
5. Confirm the artifact revision and review state before implementation.
6. Preserve the baseline when scheduling a later retest.

Example-mode records use separate demonstration identifiers and do not become live research evidence.
