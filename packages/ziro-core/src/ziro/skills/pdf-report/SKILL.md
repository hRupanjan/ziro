---
name: pdf-report
description: Use this skill to generate a clean multi-section PDF report (title, headings, paragraphs, bullet lists, and simple tables) with reportlab. Ideal for research summaries, briefs, and structured documents where you have the content in hand and just need it laid out as a polished PDF. First-party and freely editable — distinct from the general-purpose `pdf` skill.
license: First-party (MIT). Freely editable.
---

# PDF Report Generation

A ready reportlab template for turning structured content into a polished PDF.
Use this when the task is "produce a report / brief / summary as a PDF" and you
already have the material — it removes the layout work.

## The optimum flow (follow this exactly)

1. **Load the template** for reference:
   `load_skill_ref(skill_name="pdf-report", filename="report_template.py")`.
2. **Author a build script with `write_file` at `tmp://build_report.py`** (scratch,
   not the project) — never `run_shell` + `python -c` or a heredoc. Write the
   whole program verbatim; there is no quoting to fight. Put your content into a
   `REPORT` dict (see the schema below) and call `build_report(REPORT, "<path>")`
   with the project-relative path the user asked for (e.g. `"out/report.pdf"`).
3. **Run it by path, from the project root:** `run_shell` →
   `python "$ZIRO_SCRATCH/build_report.py"`. Do not `cd "$ZIRO_SCRATCH"` first, or
   the relative output path lands in scratch instead of the project.

The template is self-contained (only `reportlab`), so the build script can either
`import` it after copying, or — simplest — paste the template's `build_report`
function into your build script alongside your `REPORT` data and run that one file.

## Content schema

`build_report(report, out_path)` accepts a dict:

```python
REPORT = {
    "title": "Best Bio-Science Colleges in Kolkata",
    "subtitle": "A short comparative brief",          # optional
    "sections": [
        {
            "heading": "Overview",
            "body": ["First paragraph.", "Second paragraph."],   # list of paragraphs
        },
        {
            "heading": "Top picks",
            "bullets": ["College A — reason", "College B — reason"],
        },
        {
            "heading": "Comparison",
            "table": {
                "header": ["College", "Focus", "Notes"],
                "rows": [
                    ["College A", "Genetics", "Strong labs"],
                    ["College B", "Microbio", "Good faculty"],
                ],
            },
        },
    ],
}
```

Each section may carry any of `body` / `bullets` / `table` (all optional). Sections
render in order. See `scripts/report_template.py` for the full, editable renderer.

## Notes

- Never use Unicode sub/superscript glyphs in reportlab (they render as black
  boxes); use `<sub>`/`<super>` markup inside paragraph text instead.
- `build_report` creates the output's parent directories.
- For non-report PDF operations (merge, split, extract, forms, OCR), use the
  general `pdf` skill instead.
