# BUCT Bohrium Playground p2 Scientific Skills

Public working copies of ten Skills developed for the BUCT Bohrium Playground Period 2 challenges.

| Directory | Challenge | Skill |
|---|---|---|
| `challenge-a0e888fa/` | Research Data Cleaning and Processing | Field-level, auditable cleaning of published aggregate-table transcriptions |
| `challenge-c0e1e220/` | Statistical Analysis and Interpretation | Auditable descriptive and inferential statistics with effect sizes and confidence intervals |
| `challenge-9562cc8d/` | Research Data Visualization | Reproducible scientific figures with source-data and export checks |
| `agent-6aefb2fd/` | Multi-step Data Analysis Agent | Import, cleaning, statistics, visualization and reporting with checkpoints |
| `challenge-c6011c12/` | Scientific Graphics: Series Asset and Style Unification | Source-preserving figure series with reusable assets and real SVG rendering |
| `challenge-f2630d48/` | Scientific Graphics: Label Correction and Bilingual Layout | Exact SVG text correction with non-target preservation and atomic publication |
| `challenge-aa714625/` | Scientific Graphics: Export and File Preflight | TIFF/PDF/EPS export with measured technical checks and honest failures |
| `ppt-c7b80f0d/` | From Research Paper to Academic Presentation | Page-level claims, evidence mapping, editable OOXML slides and speaker notes |
| `ppt-6ad93034/` | Academic Presentation Generation and Editing | Authorized-page editing, figure provenance, version rollback and visual gates |
| `ppt-710fbc72/` | Academic Presentation Template and Layout Adaptation | Real master/layout/theme inheritance, layout checks and cross-template validation |

Each directory is an independent submission package containing `SKILL.md`, `SUBMISSION.md`, and only the text resources required by that Skill. Local development used explicitly synthetic fixtures or a cited public paper, separate solver and no-Skill baseline agents, and independent validation agents. Local comparison scores are not official Playground scores.

## Use

Open the relevant `SKILL.md` for triggers, dependencies, runtime inputs, outputs, limitations, and a minimal synthetic example. Scripts resolve resources relative to the Skill directory and do not require the original development machine.

## Provenance

- Competition page: https://play.bohrium.com/station/buct/p2
- Development and validation: SciMaster orchestration with separate solver, no-Skill baseline, verifier and revision agents.
- The Skills were frozen after local independent validation; platform evaluation remains authoritative.
