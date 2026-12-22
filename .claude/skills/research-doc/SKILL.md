---
name: research-doc
description: Write or update a research document in docs/research/ - one file that holds the system design (today and target) and one numbered section per decision question (options, diagram, recommendation, decision), plus evidence, cost, gates and sources. Use for every research card, every "compare options", "which platform or model", "ADR" or "system design" request, and when the user decides an open question in an existing research file. Do not create separate ADR or system-design pages.
---

# Research document: system design and decisions in 1 file

1 research card makes 1 file: `docs/research/NN-<slug>.md`. It replaces a separate ADR, a separate system-design page and an "options" note. The reference example is [`docs/research/16-streaming-stt-websocket.md`](../../../docs/research/16-streaming-stt-websocket.md).

## Rules

- 1 file per research. Never create `docs/adr/`, a system-design page or a second research file for the same topic. Put a new finding into the question it answers.
- A spec in `docs/specs/` exists only when the card asks for one or a build starts. Write it with the `superpowers:brainstorming` design format: intent, goals, non-goals, anti-goals, constraints, approaches, the decided design per part, cost, build order with gates, and what is left to the builder. File name `YYYY-MM-DD-<topic>-design.md`. The implementation plan (`superpowers:writing-plans`) goes in the same folder as `YYYY-MM-DD-<topic>-plan.md`. Never use `docs/superpowers/specs/` or `docs/superpowers/plans/`. It links to "question N" of the research file and does not copy the options tables. Run the builder check of that skill (a fresh subagent reads the spec as the builder) and fix what it finds in both files.
- Read the code before you write a mechanism into a spec. A spec that names a lock, a secret or a header must match the code on `master`.
- No history. Do not write "update 2026-…", "the user asked", "first design", "decision 8 replaces 7", card names or memory IDs. When something changes, rewrite the text so that it states the current result. Dates are allowed only for measurements and prices.
- 1 numbered section per question: `## Question N: <question>?`, then `### Options` (a table), then `### Recommended: <option>` or `### Decision: <option>`, then `Why:` bullets.
- Name each option once (A, B, R1, R2…) and use the same name everywhere ("question 5, option R1").
- Mark each fact that nobody checked as "not verified". Give each source an ID (`[M4]`) and list it under "Sources".
- Diagrams: Mermaid, with the style rules of the `diagrams` skill. Draw a diagram only when it shows a difference between options or a flow in time. Copy the current-system diagrams from `docs/` or an earlier research file. Do not draw them again.
- Prose in Simplified Technical English, as all docs in this repo.

## Steps

1. Get the next number: `ls docs/research | sort | tail -3`. Copy [`template.md`](template.md) to `docs/research/NN-<slug>.md`.
2. Fill "Need" from the requirement source (card, contract, issue): 1 table of needs, then the project rules that every option must keep.
3. Fill "System today": copy the diagrams of the parts that the change touches.
4. Write the question list first, in the summary table. Each row is a choice that the user must make or approve. Usually 3 to 10 questions.
5. Research each question. Run independent web searches in 1 turn. Put each result straight into the options table of its question, with source IDs.
6. Fill "Target system" from the recommended options: the table "today and target", the new path diagram, 1 sequence diagram of the main flow and the table "What the build changes".
7. Fill "Question N: cost", "Consequences" and "Gates before the build". A spike that costs money needs the user's approval and the price first.
   A spike is throwaway. Keep its scripts, test audio and venvs outside the repo (for example in `/tmp/<card>/`), and do not change product code or repo test tools for it. Write the method, the data source and the numbers in "Evidence", so another person can repeat the spike. Delete the spike files when the research is decided. Product code changes come only from the spec and the plan.
8. Run the checker and the render check:

   ```sh
   python3 .claude/skills/research-doc/check.py docs/research/NN-<slug>.md
   ```

   Then use the render check of the `diagrams` skill (`preview.html?f=docs/research/NN-<slug>.md`, the tab title must start with `OK`).
9. Add the file to the table in `docs/README.md` when it describes a part of the system. Register it as the card output.
10. Ask the user about each open question with 1 AskUserQuestion call: 1 question per row of the summary table that is not decided, the recommended option first.

## When the user decides a question

Change only the research file (and the spec, if it exists). Do it in place:

1. Summary table: status "**Decided**", and the decided option in the option column.
2. The section: `### Recommended:` becomes `### Decision:`. Add `**Status: decided. The <thing> is <option>.**` under the heading.
3. Change the text of other questions, the target diagrams, the cost table and the build table that depend on it. Search for the names of the rejected options and fix each place that shows them as the plan.
4. Keep the rejected options in their table. The "Why" bullets say why they lost.
5. Run the checker again. Save the decision to project memory when a later card needs it.

## When spikes run

A spike is a throwaway test that gives evidence for a question. Its scripts do not stay in the repo.

1. Put the spike scripts, data, weights and virtual environments outside the repo, in `/tmp/<card>/` (see step 7).
2. Write the results into the research file: a section `## Evidence: spikes <n> to <m> on <machine>`, with the date, the cost, the data, the setup facts that the build needs (versions, weights repo and revision, the commands that worked) and 1 row per fact with its test and result.
3. In "Spike before the build", mark the spikes that ran. Keep only the open spikes in the table.
4. After the results are in the file, delete the spike scripts. Do not leave a path to them in any doc. Write "The spike scripts are deleted" in the clean-up line of the evidence section.
5. Stop every process and cloud resource that the spike started. List the data that stays in `/tmp/<card>/` with its size, and ask the user if it can go.

## Checker

`check.py` reads 1 research file and fails when:

- a required section is missing (Need, System today, Summary of the questions, Target system, Consequences, Gates before the build, Sources);
- a `## Question N` section has no `### Options` table, or no `### Recommended:` or `### Decision:`;
- the summary table and the question sections do not have the same numbers;
- the file has history words (`Update 20`, `the user asked`, `first design`, `decision <n> replaces`, `ADR`);
- a relative link points to a file that does not exist;
- a source ID in the text (`[M4]`) is not in the "Sources" list.

It does not check facts or diagrams. Use the render check for diagrams.
