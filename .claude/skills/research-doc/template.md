# Research NN: <Topic, as the result: "X for Y as Z">

- Status: proposed, not built. <Question N is decided: option. All other questions have a recommended option.> The user approves before a build card starts.
- Date: YYYY-MM-DD. <Build design: [`../specs/YYYY-MM-DD-<slug>-design.md`](../specs/YYYY-MM-DD-<slug>-design.md), only if it exists.>
- Cost of this research: <$0, or the spike cost>.

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

<1 sentence: who needs what. Requirement source with a link or a commit.>

| Need | Value |
|---|---|
| <need> | <measurable value> |

Project rules that every option must keep:

- No public service.
- Min instances 0 (no keep-warm, unless it is an approved exception).
- 1 model per Terraform root.
- Reuse what exists: <the parts that this research can reuse>.

## System today

<2 or 3 sentences: what exists and why it does not meet the need.>

### <Path or flow that the change touches>

```mermaid
flowchart LR
    %% Copy the current diagram from docs/ or an earlier research file.
```

- <1 fact per bullet that the diagram cannot show.>

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [<Question>?](#question-1-<anchor>) | <option> | Recommended |

## Target system

### Today and target in 1 table

| | <Part today> | <Target> |
|---|---|---|
| <property> | <value> | <value> |

### <The new path>

```mermaid
flowchart LR
    %% The target path. Colors: public, private, cost (diagrams skill).
```

### <The main flow in time>

```mermaid
sequenceDiagram
    participant A as <client>
    participant B as <service>
    A->>B: <step>
```

### What the build changes

| Part | Change |
|---|---|
| `<path>` | <change, or "No change"> |

---

## Question 1: <Question>?

<1 or 2 sentences: why this choice matters, and what limits it.>

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. <recommended>** | <...> | <...> | <...> | **Yes** |
| B. <other> | <...> | <...> | <...> | No |

### Recommended: option A

Why:

- <reason>
- <reason>

---

## Question N: What does <unit of use> cost?

Assumptions: <load, prices with date and source ID, idle time, cold starts>.

| Part | Per <unit> |
|---|---|
| <part> | $<n> |
| **Total** | **about $<n>** |

| Exception or alternative | Cost |
|---|---|
| <keep-warm, other option> | <cost> |

### Recommended: <option>

Why:

- <reason>

## Consequences

Good:

- <result>

Bad:

- <result>

## Gates before the build

| Gate | Pass rule |
|---|---|
| 1. <what to measure> | <number that must pass> |

## Evidence: <spike or measurement name>

Date: YYYY-MM-DD. <CPU only or GPU, cost.> <Delete this section when nothing was measured.>

Setup:

- <what ran where, versions>

| # | Fact | Test | Result |
|---|---|---|---|
| 1 | <fact> | <test> | **Pass.** <numbers> |

Clean-up: <every resource that was deleted>.

## Sources

- [X1] <title>: <url>
