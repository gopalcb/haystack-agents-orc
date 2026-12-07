# Agent instructions

- Before editing, read [ARCHITECTURE.md](ARCHITECTURE.md), [CODING-RULES.md](CODING-RULES.md), and the relevant sections of [CODE-MAP.md](CODE-MAP.md). Open the mapped source and callers to verify behavior and reuse existing code where it fits.
- Maintain `CODE-MAP.md` in the same change as the code. List repository files and each defined class, function, and method, including private and nested symbols. Give each a brief description of what it does. Update the map when mapped files, symbols, or responsibilities change. Omit test files and symbols defined for testing, dependencies, and generated runtime files.
- Maintain `CODING-RULES.md` as the standing guide. When the user corrects a coding approach or sets a lasting preference, update the relevant rule in the same change and remove any conflicting guidance. Follow the latest user instruction and keep one-off directions scoped to their task.
- Before finishing, review the changed files against the map and rules, then run the relevant checks. Update `ARCHITECTURE.md` when system boundaries, data flow, or runtime setup changes.
- When writing code, primary focus is not writing many lines of code, primary focus is writing less code and that works perfectly.

- Must follow `github-branching-policy.yaml` for github operations. You are not allowed to update `github-branching-policy.yaml`. In summary, never push to main branch.
