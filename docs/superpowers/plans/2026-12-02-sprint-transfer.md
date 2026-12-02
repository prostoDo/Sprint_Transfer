# Sprint transfer implementation plan

**Goal:** Implement tickets 01–05 in `.scratch/sprint-transfer/issues/`.
**Spec:** `docs/superpowers/specs/2026-12-02-sprint-transfer-design.md`.
**Architecture:** Python 3.9 standard library; one shared HTTP client and rate limiter; workflow frozen at preview; native credential adapters loaded only on their OS.

## Constraints and seams

Fixed BOARD-4126 and https://tracker.wb.ru; exact three status exclusions; Basic token as supplied; timeout 30 seconds; maximum five requests per second; three read attempts. No live tracker mutations or existing credential changes during verification. The tickets explicitly specify fake HTTP and system-call seams; tests use those public boundaries and terminal workflow.

## Tasks

- [x] 01: Write and run failing preview tests; implement validated API lists, selection, status filtering and preview; run focused tests and type checking.
- [x] 02/05: Write failing workflow tests one behavior at a time; implement confirmation, per-task recheck, individual transfer, classified failures and two-sprint reconciliation; run focused tests and type checking.
- [x] 03/04: Write failing credential tests; implement macOS Security.framework and Windows Credential Manager adapters with injected native calls; test first/repeated/replacement flows and errors without real secrets.
- [x] Document VS Code launch, outcomes, concurrency limits and unverified Windows/native/live API checks.
- [x] Run full suite once, compile/type checks; review Standards and Spec independently; fix findings and commit.

## Review focus

Malformed or duplicate identifiers must never broaden a transfer; redirects must not leak authorization; interrupted writes must reconcile or report unknown; HTTP errors must never expose response bodies; native secret buffers must be released. Common authorization/operation failure stops processing, while demonstrably task-specific denial continues. Windows and live service behavior must not be claimed from fakes.

## Decisions

The direct implement request authorizes implementation of the supplied tickets despite draft labels in older design documents. This folder has no existing repository: initialize a local Git repository and preserve all supplied documents. Use no external runtime dependencies. No static type checker is present initially; seek an available checker and report limitations accurately.

## Verification and review

- Python 3.9.6: focused tests run during implementation; final suite 30 tests.
- Static checks: mypy 1.19.1, Python target 3.9, both darwin and win32 platforms. Temporary checker installed under /private/tmp; runtime remains standard-library-only.
- Compilation and both command entry points verified. macOS framework loading verified without reading/writing secrets. Real native credential operations, real Windows execution and live WB API remain unverified.
- Standards independent review: one P2 finding, misleading cancellation after completed writes. Regression test observed failing, CLI now returns 1 and warns to inspect both sprints when workflow interruption escapes.
- Spec independent review: one P2 finding, integration-test replacement was unconditional. Corrected first/repeated/replacement flows and prompt-count assertions; focused tests pass.
- No deferred review findings. Supplied source documents retain their original status labels; the user’s implement request is the execution authority.
