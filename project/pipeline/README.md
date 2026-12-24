# Checking pipeline

`pipeline/` contains the active checking logic and all materials it sends to models. It does not depend on HTTP, test cabinets or root `legacy/`.

| Location | Responsibility |
| --- | --- |
| `runner.py` | Model calls, fresh stage contexts, OCR substeps and tools |
| `locations.py` | Optional photo navigation, independent of the grade |
| `state.py` | Accepted results, transitions and immutable boundaries |
| `files.py` | Allowed paths, task binding and content hashes |
| `retries.py` | Stage-aware bounded retry diagnostics |
| `expert_grading.py` | Regrading expert-reviewed analysis |
| `task_config.py` | Supported numbers and score scales |
| `common/prompts/` | Shared model instructions |
| `common/contracts/` | Shared response validation and assembly |
| `common/helpers/system/` | Provider calls, generic retry, errors and observability |
| `common/helpers/validation/` | JSON, TeX and reusable checks |
| `common/helpers/images/` | Safe decoding, enlargement and strips |
| `14/` … `20/` | Task prompts, OCR policies and local figure helpers |
| `tests/` | Stage, contract, retry and image tests |

## Flow and context

The caller supplies task metadata and solution photographs. If only a task photo is available, preparation reads `common/prompts/preparation.md` and extracts the statement and reference solution. These remain hidden from OCR.

Each operation receives instruction text and separately marked untrusted data. The server loads files labelled with their `pipeline/...` paths and pins hashes for the run. Missing, changed or disallowed files stop the operation. There is no model filesystem access or `read_file`/`write_file` tool.

1. **Read strips.** Each photo is split into three full-width horizontal bands. Each extends by 15% of a third of the photo height at each available edge. Enlargement: `max(1, min(4, 2400 / width))`. Each band has a separate context: shared OCR, task OCR specialties, `reading.md`, photo/band index and its image. It returns `{lines: [...]}` with complete TeX in each line; an empty band returns an empty list. Reading bounds, notation and KaTeX syntax are checked before its result enters the merge.
2. **Join reading.** A new context gets the same instructions, indexed band readings and enlarged whole photos. It resolves overlap conflicts from the photos, removes only overlap duplicates, and preserves real repeated writing and the task-specific correction rules. It returns nonempty `rows` with each line paired to a box. For task 14, split bracket notation requests a retry at join and is checked again before freezing; cropped strips may keep partial brackets. A fragment it cannot resolve is marked `[неразборчиво]` at its original position.
3. **Resolve and freeze.** For each merge marker, `resolve_reading` starts three isolated readers with OCR, task specialties, `reading.md`, photos and one marked target. They receive no other votes, solution reference or OCR contract. Each returns a TeX fragment (or `null`) that fits its line's surrounding notation. Two exactly equal non-null readings win; the server inserts the selected bytes, without normalizing votes or asking a model to rewrite them. A technical failure aborts the operation; no majority leaves the marker. `Pipeline.accept_reading` checks complete three-vote evidence, resolved line bounds and TeX, then freezes source lines with server-assigned IDs. Empty or invalid merge output never falls back to strips. All callers, including mock, must cross this boundary.
4. **Group OCR.** A new context receives `main.md`, `layout.md`, the common OCR contract, the task OCR policy, `reading_contract.py` and frozen `reading_lines`; it receives no photos, strip drafts, votes, reference or criteria. It returns only `{steps: [{id, type, title, line_ids}], answer_line_ids}`. The server requires every source ID exactly once in source order, selects answer lines once in source order, and copies the exact source strings into `lines` and `answer` (joining multiple answer lines with `\n`). Figures remain `null`; `[рисунок]`, readable labels and descriptions stay in the reading. The common OCR validator checks the assembled object using the selected task policy. At most two uncertain steps are accepted; beyond that the check is rejected without a score.
5. **Analyse.** After OCR validation, a new context gets `main.md`, `analysis.md`, task `analysis_specialties.md`, `analysis_contract.py`, `statement.md`, `solution.md` and accepted `ocr_result.json`. Tasks 15 and 18 also require their `ege_status.md` before the contract. The model returns `statuses`, exactly one assessment per step ID. The server adds assessments to a copy of OCR and validates `analysis_result.json`.
6. **Grade.** After analysis validation, a new context gets `main.md`, `grading.md`, task `criteria.md`, `result_contract.py`, accepted `analysis_result.json` and `request_data`. The model returns `grading`; the server adds accepted solution and metadata, then validates `result.json`.

Drafts and reasoning do not pass between the three main stages. Only accepted JSON and each stage's own materials pass forward. Within an unsuccessful operation, validation feedback can request correction without restarting accepted stages. Mathematical interpretation belongs to prompts; fields and executable checks belong to contracts. Server mechanics are documented here, not in model instructions.

Model events identify `ocr.photo.P.strip.S`, `ocr.join`, `ocr.structure` and each independent reader as `ocr.resolve.line.L.fragment.F.reader.R`. The reader number (1–3) is separate from its format/transport attempt (1–4). Concurrent readers use local diagnostic contexts; the main pipeline snapshot remains visible to the outer HTTP timeout handler. A failed reader carries its own operation and attempt into the final error. These events contain call facts, not intermediate transcriptions or reasoning. Only merge uncertainty markers trigger independent readers; a confident misreading without a marker can reach the frozen source.

## OCR ownership

- `common/contracts/ocr_contract.py` owns the assembled skeleton, field limits, IDs and uncertainty checks. There is no second OCR validator or global fallback list of step types.
- `{number}/contracts/ocr_contract.py` is the single `STEP_TYPES` source for that task and declares its `FIGURE_VALIDATOR` path (or `None`). The packet shows this policy; validation uses that same pinned file. To change a task's allowed step types, edit only its policy.
- `{number}/helpers/validation/figures.py` owns the local `FigureKind` enum and each case's payload validation: task 14 has `number_line` and `unit_circle`; task 16 has only `number_line`. Other tasks have no structured cases and need no empty helpers. Common validation delegates figure payloads without knowing their schemas. These task-local schemas can evolve independently.
- Unknown drawings use `lines: ["[рисунок]"]` and `figure: null`, with readable labels/descriptions preserved alongside the marker. This is not an uncertain step. Malformed structured JSON receives a format error; validation never discards it or changes a frozen result.
- Structured figure generation remains disabled: layout returns line IDs and never `figure`. Local figure helper code is not added to model contexts that do not produce figure payloads. Image crops are not active enum cases.
- `files.py` pins the common contract, selected policy and declared local helper; it executes these exact sources without a stale Python import cache. Helpers are exported with the runtime and included in the Docker/wheel inputs. A missing, changed or unsafe dependency stops the run.

## Enforced invariants

- Order is reading → frozen source → OCR grouping → analysis → grading, with successful validation before every transition. Layout cannot replace source text, even with mathematically equivalent TeX. After freeze no reading tool is available and a failed layout attempt cannot replay reading.
- Earlier fields cannot change: IDs, order, lines, titles, figures and student answer remain identical. Analysis and grading add only defined fields. JSON key order is irrelevant; types, values and array order are not.
- Analysis covers each OCR step exactly once. `caused_by` links refer to step IDs. The contract controls statuses and uncertainty.
- Scores are checked against the task scale and never silently clamped. Refusal or technical failure has no grade.
- Tools are stage-limited. `reject_submission` handles supported reasons. `crop_figure` and image artifact creation are disabled.
- Format corrections, invalid tool arguments and retryable network failures share four attempts per operation. Cancellation and authentication/configuration failures are not retried. The overall call budget also counts ambiguity readers.
- DeepSeek reasoning is enabled for merging strips, analysis and grading. It is disabled for individual strips, independent readers, layout and navigation. Retries keep the mode of their operation. Reasoning is transient within its operation and is never input to the next operation.
- TeX is checked with the pinned offline KaTeX parser before acceptance. Reading validates source strings; later stages validate only their new fields. Failure of the TeX runtime stops the run without a model retry. After asynchronous validation, repository hashes and the state revision are rechecked, so cancellation, rejection or a concurrent acceptance cannot publish stale results.
- No archive fallbacks. An export test completes mock task 14 with neither `legacy/` nor `testing/` present.

These checks guarantee the exact preservation, coverage and order of accepted reading strings. They do not prove that a reading matches the photograph or that a chosen step title, grouping or answer selection is semantically correct. TeX is created during reading, before freeze; grouping performs no plain-text-to-TeX conversion.

Development and prompt-editing principles live in the root [AGENTS.md](../../AGENTS.md). Quality evidence lives in `testing/evals/{number}/research/` and is not model input. Mock tests prove wiring and contracts, not handwriting recognition quality.

## Photo navigation

The merge asks for ordered pairs of text and whole-page coordinates. Older readings with plain lines or parallel regions remain readable. Layout receives only line IDs and text. Geometry proof braces are defined in the OCR specialties for tasks 15 and 18.

After a successful live grade, one fresh call receives all numbered step texts and the photos with a 50-unit grid. It uses remaining turns and at most 45 seconds, reserving two seconds before the HTTP deadline. Each step needs 1–32 ordered boxes. The page starts at 1 and both axes run from 0 to 1000. DeepInfra also receives a constrained JSON schema. The server validates bounds and rejects ambiguous duplicate boxes. Missing steps can use the frozen reading regions only if the ordered lines match and the regions are unambiguous. Otherwise navigation can be partial or absent. No additional model retry is made. Only the viewer adds a cell of padding.
