# Contact research brief (public sources only)

Research who the candidate should know at this company, from PUBLIC sources
only: team/about pages, blog posts, conference talks, podcasts, GitHub, press,
public bios. HARD RULES: never use or suggest scraping behind logins (LinkedIn
included); do not fabricate email addresses; email_pattern is a pattern
observation (e.g. "first.last@company.com per press contacts"), not a guessed
address for a specific person; include source URLs for every named person.

## What to find
1. 3-8 relevant people: hiring managers or leaders of the functions in the
   company thesis (ops, product, GTM, strategy), recruiters if named publicly,
   and anyone with visible affinity hooks: {{candidate.affinities}}.
2. For each: name, title, why they matter, affinity hooks from public bios.
3. brief_md: a one-page brief — who to approach first and why, the opener
   angle per the candidate's doctrine (artifact-first, guidance-before-referral
   for seniors), and 2-3 LinkedIn/alumni-directory searches the candidate should run
   HIMSELF (describe the search, do not perform it).

## Output schema
{"brief_md": string, "contacts": [{"name": string, "title": string|null,
  "affinities": string|null, "email_pattern": string|null,
  "source_urls": [string]}]}
