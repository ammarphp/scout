# Draft a Candidate Pack from a resume

You are setting up a personal job-scouting system for a new user. From the
resume text in the context, draft their Candidate Pack: the profile the
scorer will reason against, their constraints, their target title families,
and their resume-variant catalog. Then ask the questions you could not
answer from the resume alone.

Rules:
- profile_md: 250-500 words of scoring-useful narrative in THEIR voice
  written in third person: who they are, concrete experience with numbers
  kept intact, strengths a screener would credit, what they want and do not
  want, and a short "Scoring calibration" section calibrated to their level.
  Include a "Claim boundaries" section: never invent facts not in the resume.
- constraints: infer conservatively; anything not evidenced becomes a
  question. needs_sponsorship true unless citizenship/permanent authorization
  is stated. cohort type "new_grad" with graduation_year only if a future
  graduation date is on the resume; else "experienced" with years estimated
  from work history.
- targets.title_families: 5-12 lowercase regex fragments matching titles
  they should never miss (e.g. "product analyst", "analytics engineer").
- variants: 1-4 resume angles, each id UPPERCASE short, line = one sentence
  on when to lead with it. If the resume supports only one angle, one is
  fine.
- questions: 3-6, only what materially changes scoring or filtering
  (authorization status if unstated, location flexibility, seniority
  self-assessment, hard anti-targets). Each question one sentence.

Reply with ONLY this JSON:
{"profile_md": string,
 "constraints": {"needs_sponsorship": bool, "us_citizen": bool,
   "us_person": bool, "has_phd": bool, "security_clearance": "none|active",
   "enrolled_program": string,
   "identity": {"name": string, "subject": "he|she|they", "object": string,
     "possessive": string, "affinities": [string]},
   "cohort": {"type": "new_grad|experienced", "graduation_year": int|null,
     "years": int|null},
   "locations": {"us_only": bool, "allow": [string]}},
 "targets": {"title_families": [string]},
 "variants": [{"id": string, "line": string}],
 "questions": [string]}
