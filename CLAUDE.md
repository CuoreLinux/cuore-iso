# Instructions for AI coding sessions

This is Cuore's ISO builder. The rules, principles and workflow are the ones in the
`cuore` repository: read `../cuore/CLAUDE.md` and everything it lists first. Decisions
are recorded in `../cuore/DECISIONS.md` and the plan in `../cuore/ROADMAP.md`.

- A change is done when `make lint`, `make test` and `make security` pass here.
- The ISO is built inside a container, never with root on the host.
- Renames go through `tools/rebrand`; upstream fixes through `tools/upstream-pick`.
