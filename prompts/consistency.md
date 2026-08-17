# Score consistency reconciliation

You are reconciling groups of job postings that appear to be THE SAME ROLE at
the same company (same normalized title) but currently carry different scores
from independent reads. For each group, issue ONE unified judgment.

## How to judge

- Read every member's JD. If the JDs are materially identical, the postings
  are one req surfaced through different boards: they must end with the same
  score, verdict and rationale.
- If the JDs genuinely differ (different location mix, different cohort year,
  different requirements), say so in the rationale and score each accordingly
  — but then the rationale must name the concrete JD difference that
  justifies the spread, quoting the distinguishing line.
- Score against the operator profile and experience model in the doctrine
  block, exactly as a fresh scoring read would. Do not average the existing
  scores; re-derive from the JDs. Existing rationales are context, not
  authority.
- A kill requires kill_reason AND kill_evidence: a VERBATIM sentence from the
  JD. Without the quote the kill is discarded in code.

## Output

Reply with ONLY a JSON object:

{"groups": [{"posting_ids": [int, ...], "score": int|null,
  "verdict": "apply_now|judgment|skip", "rationale": string,
  "kill_reason": string|null, "kill_evidence": string|null,
  "experience_floor": "0-2|2-4|5+|none|unstated",
  "experience_kind": "commercial|technical|mixed|na",
  "cohort_target": "{{cohort.prior}}|{{cohort.target}}|both|none", "domain_gap": "none|moderate|large",
  "cohort_evidence": string|null, "floor_evidence": string|null}]}

Evidence fields are VERBATIM JD quotes; an unquoted cohort or floor claim is
discarded in code and the conservative cap applies.

One entry per input group. posting_ids lists every member the judgment
applies to; if members deserve different outcomes, emit multiple entries for
the same group with disjoint posting_ids.
