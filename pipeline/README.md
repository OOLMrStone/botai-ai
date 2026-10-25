# Checking pipeline

`pipeline/` contains the active checking logic and all materials it sends to models. It does not depend on HTTP, test cabinets or root `legacy/`.

| Location | Responsibility |
| --- | --- |
| `runner.py` | Model calls, fresh stage contexts, OCR substeps and tools |
| `state.py` | Accepted results, transitions and immutable boundaries |
| `files.py` | Allowed paths, task binding and content hashes |
| `retries.py` | Stage-aware bounded retry diagnostics |
| `expert_grading.py` | Regrading expert-reviewed analysis |
| `task_config.py` | Supported numbers and score scales |
| `common/prompts/` | Shared model instructions |
| `common/contracts/` | Shared response validation and assembly |
| `common/helpers/system/` | Provider calls, generic retry, errors and observability |
| `common/helpers/validation/` | JSON, TeX, OCR and reusable checks |
| `common/helpers/images/` | Safe decoding, enlargement and strips |
| `14/` … `20/` | Task prompts and OCR contracts |
| `tests/` | Stage, contract, retry and image tests |

## Flow and context

The caller supplies task metadata and solution photographs. If only a task photo is available, preparation reads `common/prompts/preparation.md` and extracts the statement and reference solution. These remain hidden from OCR.

Each operation receives instruction text and separately marked untrusted data. The server loads files labelled with their `pipeline/...` paths and pins hashes for the run. Missing, changed or disallowed files stop the operation. There is no model filesystem access or `read_file`/`write_file` tool.

1. **Read strips.** Each photo is split into three full-width horizontal bands. Each extends by 15% of a third of the photo height at each available edge. Enlargement: `max(1, min(4, 2400 / width))`. Each band has a separate context: shared OCR, task OCR specialties, `reading.md`, photo/band index and its image. It returns `{lines: [...]}` with complete TeX in each line; an empty band returns an empty list. Reading bounds, notation and KaTeX syntax are checked before its result enters the merge.
2. **Join reading.** A new context gets the same instructions, indexed band readings and enlarged whole photos. It resolves overlap conflicts from the photos, removes only overlap duplicates, and preserves real repeated writing and the task-specific correction rules. It returns nonempty `lines`. A fragment it cannot resolve is marked `[неразборчиво]` at its original position.
3. **Resolve and freeze.** For each merge marker, `resolve_reading` starts three isolated readers with OCR, task specialties, `reading.md`, photos and one marked target. They receive no other votes, solution reference or OCR contract. Each returns a TeX fragment (or `null`) that fits its line's surrounding notation. Two exactly equal non-null readings win; the server inserts the selected bytes, without normalizing votes or asking a model to rewrite them. A technical failure aborts the operation; no majority leaves the marker. `Pipeline.accept_reading` checks complete three-vote evidence, resolved line bounds and TeX, then freezes source lines with server-assigned IDs. Empty or invalid merge output never falls back to strips. All callers, including mock, must cross this boundary.
4. **Group OCR.** A new context receives `main.md`, `layout.md`, the task OCR contract, `reading_contract.py` and frozen `reading_lines`; it receives no photos, strip drafts, votes, reference or criteria. It returns only `{steps: [{id, type, title, line_ids}], answer_line_ids}`. The server requires every source ID exactly once in source order, selects answer lines once in source order, and copies the exact source strings into `lines` and `answer` (joining multiple answer lines with `\n`). Figures remain `null`; descriptions stay in the reading. The task OCR validator checks the assembled object. At most two uncertain steps are accepted; beyond that the check is rejected without a score.
5. **Analyse.** After OCR validation, a new context gets `main.md`, `analysis.md`, task `analysis_specialties.md`, `analysis_contract.py`, `statement.md`, `solution.md` and accepted `ocr_result.json`. Tasks 15 and 18 also require their `ege_status.md` before the contract. The model returns `statuses`, exactly one assessment per step ID. The server adds assessments to a copy of OCR and validates `analysis_result.json`.
6. **Grade.** After analysis validation, a new context gets `main.md`, `grading.md`, task `criteria.md`, `result_contract.py`, accepted `analysis_result.json` and `request_data`. The model returns `grading`; the server adds accepted solution and metadata, then validates `result.json`.

Drafts and reasoning do not pass between the three main stages. Only accepted JSON and each stage's own materials pass forward. Within an unsuccessful operation, validation feedback can request correction without restarting accepted stages. Mathematical interpretation belongs to prompts; fields and executable checks belong to contracts. Server mechanics are documented here, not in model instructions.

## Enforced invariants

- Order is reading → frozen source → OCR grouping → analysis → grading, with successful validation before every transition. Layout cannot replace source text, even with mathematically equivalent TeX. After freeze no reading tool is available and a failed layout attempt cannot replay reading.
- Earlier fields cannot change: IDs, order, lines, titles, figures and student answer remain identical. Analysis and grading add only defined fields. JSON key order is irrelevant; types, values and array order are not.
- Analysis covers each OCR step exactly once. `caused_by` links refer to step IDs. The contract controls statuses and uncertainty.
- Scores are checked against the task scale and never silently clamped. Refusal or technical failure has no grade.
- Tools are stage-limited. `reject_submission` handles supported reasons. `crop_figure` and image artifact creation are disabled.
- Format corrections, invalid tool arguments and retryable network failures share four attempts per operation. Cancellation and authentication/configuration failures are not retried. The overall call budget also counts ambiguity readers.
- Every model call, including retries and independent readers, keeps reasoning enabled. Reasoning is transient within its operation and is never input to the next operation.
- TeX is checked with the pinned offline KaTeX parser before acceptance. Reading validates source strings; later stages validate only their new fields. Failure of the TeX runtime stops the run without a model retry. After asynchronous validation, repository hashes and the state revision are rechecked, so cancellation, rejection or a concurrent acceptance cannot publish stale results.
- No archive fallbacks. An export test completes mock task 14 with neither `legacy/` nor `testing/` present.

These checks guarantee the exact preservation, coverage and order of accepted reading strings. They do not prove that a reading matches the photograph or that a chosen step title, grouping or answer selection is semantically correct. TeX is created during reading, before freeze; grouping performs no plain-text-to-TeX conversion.

Development and prompt-editing principles live in the root [AGENTS.md](../AGENTS.md). Quality evidence lives in `testing/evals/{number}/research/` and is not model input. Mock tests prove wiring and contracts, not handwriting recognition quality.
