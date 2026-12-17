---
name: pptx-evidence-local-edit
description: Edit only designated slides of an existing academic PPTX with source-bound text, original paper figures and notes; emit per-page diffs, protected-page hashes, rollback versions and honest render checks. Use for iterative slide revision, figure replacement and evidence-preserving presentation edits.
---

# Evidence-bound local PPTX editing

## Scope
Use an **existing PPTX** plus actual paper/material. Supported operations are named-shape text replacement, named-shape deletion, PNG/JPEG figure insertion and replacement of an existing notes body. Preserve slide order/count, masters, layouts, themes, footers and every non-target slide. This does not create a deck from nothing, redraw scientific data, invent missing notes parts, or guarantee automatic overflow repair.

Core editing is cross-platform Python standard-library ZIP/OOXML only. Do not install `python-pptx`, use Office/COM, or require a particular desktop application. Work in `/app/work`; deliver to `/app/output`.

## Procedure
1. Read actual `/input/case.json`, `/input/task.md` and referenced files. Resolve paths from the case, identify the starting PPTX, target page numbers and constraints. Do not infer scientific content from filenames or labels.
2. Read the actual PDF/material. Bind every factual edit to `source.paper` and a precise `source.locator` (PDF page plus section/figure/table). Preserve symbols, values and uncertainty; omit unsupported claims.
3. For a figure, inspect the source page and extract/crop the **original** figure with available PDF tools. Record figure number, exact original caption, page and crop provenance. Never substitute a generated/plausible chart. Check reuse terms when supplied. If a separate editable caption is used, crop out any caption embedded in the bitmap so the number/caption appears only once; preserve the graphic's aspect ratio.
4. Inspect PPTX ZIP XML before planning. Determine page order from `ppt/presentation.xml` and its relationships, not slide filenames. Find unique direct-shape `p:cNvPr@name` values and existing notes-body placeholders. Keep protected parts untouched.
5. Materialize `/app/work/edit_plan.json` (example below). Copy **every field** from the case's `output_contract` into the plan object with real initial values, and copy the actual `case_id`; do not leave schema strings such as `"string"`. All operations must target declared pages. Add `page_evidence`: one entry for every non-target page, each with `slide` and `source.paper`/`source.locator` for its inherited content (plus optional `claims`, `figure`, `notes`). Missing non-target sources fail before v1 is written.
6. Run:
   ```bash
   python /skills/weekly-skill/pptx_local_edit.py /app/work/edit_plan.json
   ```
   The command exits 0 with `status=partial` when editing succeeded but real portable rendering or verified visual review is missing. Exit 1 means edit/validation failure; inspect `result.json`, `run_log.json` and protected v0.
7. Check `result.json`, `page_diff.json`, `non_target_comparison.json`, `versions.json`, `export_checks.json` and `run_log.json`. `page_evidence_map` must contain every presentation page in page order: target pages aggregate `claims`/`figure`/`notes`/`locators`; non-target pages say `status=unchanged`, retain their source and protection hashes. Changed pages must equal the requested targets; non-target slide XML, relationships, notes and structure hashes must be unchanged. The source-image hash must match embedded media. v2 must be byte-identical to v0.
8. The tool first tries real `soffice`/`libreoffice` PDF export, then `pdftoppm` PNG rendering for v0/v1/v2. If unavailable/failing, retain the editable PPTX, mark **partial**, state exactly what is missing, and never call a homemade preview a render. PDF/PNG hashes are recorded when export succeeds.
9. If real PNGs exist, visually inspect every edited and control page for clipping, overflow, font substitution, image cropping, duplicated/mismatched caption or page text, and footer/template damage. Programmatic export alone leaves the result **partial**. To finalize a native render as `success`, supply optional `visual_review_file` (absolute or plan-relative JSON) with `reviewer`, `inspection_method`, `inspected_at`, and `versions.<start|edited|rollback>.slides`; every slide record needs `slide`, `png`, `sha256`, `pass:true` and a concrete `observation`. The tool verifies reviewed paths/hashes against its real PNGs. An external PowerPoint-only inspection is useful evidence but does not turn a run without native exports into portable `success`.

## Operations
- `set_text`: `slide`, `shape`, `text`, `reason`, `source`; newline creates paragraphs while retaining the first run's formatting.
- `delete_shape`: `slide`, `shape`, `reason`; intended for a designated placeholder.
- `insert_figure`: `slide`, unique `shape`, `image`, `figure_number`, `caption`, `source`, and integer EMU `x/y/cx/cy` (914400 EMU/inch; 12700 EMU/point). No cropping or data transformation is applied.
- `set_notes`: `slide`, `text`, `reason`, `source`; requires exactly one existing notes body.

## Minimal illustrative plan (example, not an official result)
```json
{
  "case_id": "example-local-edit",
  "input_pptx": "/app/work/start.pptx",
  "output_dir": "/app/output",
  "target_slides": [2],
  "output_contract": {
    "case_id": "example-local-edit", "status": "partial",
    "editable_presentation": null, "page_evidence_map": [],
    "render_version_record": {}, "uncertainty": []
  },
  "uncertainty": [],
  "page_evidence": [
    {"slide":1, "source":{"paper":"Actual paper title", "locator":"Title and author block, PDF p.1"}},
    {"slide":3, "source":{"paper":"Actual paper title", "locator":"Table 2 and section 6.1, PDF p.8"}}
  ],
  "operations": [
    {"type":"set_text", "slide":2, "shape":"Title", "text":"Source-verified claim",
     "reason":"Implement requested edit",
     "source":{"paper":"Actual paper title", "locator":"PDF p.3, section 3.1"}},
    {"type":"insert_figure", "slide":2, "shape":"Paper_Figure_1",
     "image":"/app/work/figure-1.png", "figure_number":"Figure 1",
     "caption":"Exact source caption", "x":6794500, "y":1016000, "cx":2849880, "cy":4318000,
     "source":{"paper":"Actual paper title", "locator":"Figure 1, PDF p.3; crop coordinates recorded"}},
    {"type":"set_notes", "slide":2, "text":"Talk track with evidence and limits.",
     "reason":"Preserve narration evidence",
     "source":{"paper":"Actual paper title", "locator":"PDF pp.3-4, section 3.1"}}
  ]
}
```

## Outputs and recovery
`versions/v0-start.pptx` protects the input; `versions/v1-edited.pptx` is the edited deliverable; `versions/v2-rollback.pptx` proves restoration to v0. `working.pptx` mirrors v1. Version records include parents, hashes, reasons and evidence. `result.json.page_evidence_map` covers all pages rather than only edited operations. `success` requires both real PDF/PNG exports and a verified passed inspection of every exported page; otherwise a completed edit remains `partial`. If the user requests rollback as the delivered state, deliver a copy of v2 while retaining v1 and the diffs. Missing material or unchanged-page evidence, absent shape/notes, out-of-target operations or protected-part changes must fail honestly rather than silently adapt.
