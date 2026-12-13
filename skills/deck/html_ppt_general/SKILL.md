# General HTML-First Deck

Use as the visual substrate for new HTML-first decks, including paper and report decks. Paper provenance and report structure remain owned by their higher-priority companion skills. Existing-presentation beautification stays isolated in `deck.ppt_beautify`. Author editable `html_artifact` slide frames; `deck.html` remains the editable export source.

## Stage: enhance

Classify audience, scenario, talk length, tone, and primary source type before expanding the brief. Preserve scenario obligations: a pitch needs a clear ask, a technical deck needs architecture or flow, and a weekly update needs metrics and risks. Presenter, talk, and workshop requests require speaker notes on every substantive slide. Keep the visual direction provisional until planning.

## Stage: plan

Vary the slide arc, slots, grouped blocks and source imagery. Use stable ids. Consult `layout`, `scenario`, `theme` and `image-policy` as needed. Read `academic_deck_taste_v1` before choosing theme and rhythm for academic or paper decks. Default to exactly 18 academic slides or 20-26 for a full formal talk. Honor explicit counts, ranges and requests for no fixed count.

Keep authoring instructions off slides. Put intent, delivery cues and guidance in `frame.speaker_notes`, exported as hidden `data-speaker-notes` with `[Sources]` and `[Talk]`. Each metric or takeaway card needs a claim or metric with local context. Never use an ordinal alone.

Academic word targets by role are 30-65 for outlines/checkpoints, 45-100 for problem/context, 55-140 for method/algorithm, 45-110 for results/analysis and 20-60 for closing. Substantive slides require at least 30 words. Evidence units include original source visuals, native HTML tables, verifiable equations and editable mechanism diagrams. Keep all text, labels, callouts and tables native HTML or SVG.

Use a white or near-white canvas, near-black ink, thin neutral rules, one restrained accent, serif hierarchy, small sans-serif labels and large, flat evidence areas. Preserve palette metadata for accents. Avoid gradients, dark defaults, card grids, nested panels, decorative chrome and oversized sparse slogans.

Require keyboard and hash navigation without visible controls. Pagination may show one slide at a time. Keep every logical frame complete at 1920x1080 for audit and export.

## Stage: critique

Check scenario coverage, layout rhythm, per-slide word density, visual-unit slide coverage, editable structure, and whether source evidence was displaced by decorative imagery. Speaker notes must be spoken prompts, not essays or visible slide copy. A text-only deck is acceptable only when the user explicitly requests it.

## Stage: repair

Change storyboard and slots before color or type polish; split cramped slides instead of shrinking text. Restore missing visual evidence units with editable tables, equations, or mechanism diagrams when source figures alone cannot cover the planned slide count. Read `layout` and `agent-flow`. For academic deck repairs, read `academic_deck_taste_v1` when the output drifts toward dark defaults, text walls, sparse unrelated imagery, or generic framework-demo styling.
