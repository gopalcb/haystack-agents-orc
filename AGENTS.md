# Agent instructions

- Before editing, read [ARCHITECTURE.md](ARCHITECTURE.md) and [CODING-RULES.md](CODING-RULES.md). Open the relevant source files and callers to verify behavior and reuse existing code where it fits.
- Maintain `CODING-RULES.md` as the standing guide. When the user corrects a coding approach or sets a lasting preference, update the relevant rule in the same change and remove any conflicting guidance. Follow the latest user instruction and keep one-off directions scoped to their task.
- Before finishing, review the changed files against the architecture and coding rules, then run the relevant checks. Update `ARCHITECTURE.md` when system boundaries, data flow, runtime setup, or file responsibilities change.
- When writing code, primary focus is not writing many lines of code, primary focus is writing less code and that works perfectly.

- Must follow `github-branching-policy.yaml` for github operations. You are not allowed to update `github-branching-policy.yaml`. In summary, never push to main branch.
