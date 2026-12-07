# Hybrid Assist 2.0 Documentation Pack

By [Jeethendra Kumar](https://github.com/jeethk) · [github.com/jeethk/hybrid-assist](https://github.com/jeethk/hybrid-assist) · MIT License

Architecture, decisions and roadmap for Hybrid Assist 2.0, which turns the 0.2.0 plugin into a local-first, multi-model delegation layer for Claude Code. **Version 2.0.0 is implemented** in the repository root; see the root `README.md` for install and usage.

## Start here
- `HYBRID_ASSIST_2_0_ARCHITECTURE_AND_IMPLEMENTATION_PLAN.md`: architecture and roadmap (document v2.1, revised after review; see its §18 for the fixes).
- `DECISIONS_AND_ASSUMPTIONS.md`: confirmed decisions, implementation decisions, and the status of each assumption.
- `SOURCE_BASELINE_ASSESSMENT.md`: observations from the 0.2.0 archive.
- `HYBRID_ASSIST_2_0_ARCHITECTURE_AND_IMPLEMENTATION_PLAN.pdf`: **out of date.** This is the first draft (5 December 2026), before the review fixes. Use the `.md` file, or regenerate the PDF from it (for example `pandoc ... -o plan.pdf`).

## Visuals
- `diagrams/architecture.svg`: logical component architecture.
- `diagrams/delegation-sequence.svg`: delegation sequence.
- `diagrams/implementation-roadmap.svg`: phase roadmap as delivered (revised order).

SVG diagrams are vector images; open them in a browser or import them into diagram tools.

## Status
Every capability in the plan is implemented and covered by automated tests. Hosted escalation has been verified only against a local fake provider; see "Next" in plan §12.
