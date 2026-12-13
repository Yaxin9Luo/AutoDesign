# Paper2Deck Provenance

Use for academic paper decks together with `deck.html_ppt_general`, which supplies the visual substrate. Technical claims and evidence must remain traceable to the source.

## Stage: enhance

Expand the paper into a source-aware narrative without repeating thesis, mechanism, and takeaways as interchangeable summaries. Require a source-backed visual plan and speaker-note intent. Experiment setup, method, results, ablation/analysis, and limitations earn dedicated space only when the paper memory, evidence packs, or visual provenance supports them.

## Stage: plan

Ingest first. Plan claims, source slots and speaker notes before markup. Use editable frames with stable provenance metadata. Read `visual_policy`.

For the default 18-slide academic deck, follow the evidence:

1. Cover with paper identity only.
2. Outline the chapters without early conclusions.
3. Define the research question and scope.
4. Motivate the problem with source evidence.
5. Identify prior work and the gap.
6. Separate the supported contributions.
7. State one complete system-level method claim.
8. Explain the mechanism without repeating slide 7.
9. Detail the algorithm, objective or architecture.
10. Explain the experiment setup or evaluation protocol.
11. Interpret the strongest primary result locally.
12. Present secondary or robustness results.
13. Examine ablations or analysis.
14. Show qualitative behavior.
15. Identify limitations, failures or boundary conditions.
16. Synthesize implications without repeating the thesis.
17. Give distinct takeaways.
18. Close with a discussion prompt.

Merge unsupported slots into adjacent evidenced sections or substitute other supported analysis. Never invent setups, ablations, limitations, numbers, formulas or causal claims.

Plan each slide's chapter, communication job, assertion title, scope, layout family, evidence refs and speaker-note intent. Keep `[Sources]` and `[Talk]` in hidden notes. A full formal talk uses 20-26 slides and may add chapter checkpoints, architecture, datasets/metrics, implementation and efficiency analysis.

## Stage: critique

Reject missing high-value source coverage, fabricated numbers, unbound claims, absent evidence quotes, unsupported narrative slots, repeated thesis/mechanism/takeaway copy, and method/results slides that omit available paper figures or tables. Check the independent unique-source, source-placement, and visual-unit-slide targets.

## Stage: repair

Restore source ids, distinct local interpretations, and editable visual units; enlarge evidence through layout changes; and rewrite unverifiable claims around exact source evidence. Read `visual_policy`.
