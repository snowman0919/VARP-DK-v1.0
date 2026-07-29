# G08 CLI Research Workbench Evidence

## Outcome

The clean producer commit completed all nine API and all nine CLI workbench
paths. The locked sweep retained two successful and two invalid configurations,
and resume added no attempt or snapshot.

## Verification

- Producer commit: `49b518cf5c850d2987fe390b007ea844a662e652`
- Successful command paths: 18
- Locked error paths: 14
- Full Python regression: 123 tests
- Sweep: 2 succeeded,
  2 invalid configuration
- Resume version unchanged: `00000006`

## Claim boundary

This evidence establishes deterministic reference trace construction,
direct/replay agreement, provenance closure, atomic result management, and
reproduction. It does not establish RTL execution, DRAM timing, bandwidth,
latency, energy, model quality, or an architecture winner.
