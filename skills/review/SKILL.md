---
name: review
description: Get an independent second-opinion review of a diff, a file or a proposal from one or two local models before finishing a change. Use when the user asks for a second opinion, or before handing back a non-trivial change.
---

# Independent review with Hybrid Assist

1. Collect what to review: your diff (`git diff`), the changed function, or a proposal.
2. Call `hybrid_review` with:
   - `material`: the diff or code (keep it focused; for whole files, pass them in `files` by path)
   - `goal`: what the change is supposed to do
   - `independent: true` to get two models and a comparison of where they agree
   - `workspace`: the project directory
3. Treat findings as leads, not verdicts. For each one, open the cited line and confirm it. Agreement between models is a signal, not proof.
4. Fix confirmed issues. Briefly tell the user which findings you confirmed and which you dismissed, and why.
