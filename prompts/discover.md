# Weekly discovery scan

Find companies that belong in this candidate's curated universe but are not in
existing_company_slugs. Use WebSearch/WebFetch. Propose at most 8, quality over
quantity; zero is a fine answer on a quiet week.

## Where to look (the doctrine's trigger list)
1. Funding rounds ≥ $100M in the last ~30 days in: AI infrastructure, AI
   silicon/interconnect, energy for compute, physical AI/robotics, scientific
   AI, fintech infrastructure. These are rare enough to hand-count.
2. YC S23/S24 companies that have raised a $20M+ Series A/B (post-selection
   survivors at 15-60 people who need a first business generalist).
3. Incumbent acquisitions of component startups (Celestial-to-Marvell pattern)
   and strategic investments by NVIDIA/AMD/hyperscalers into suppliers.
4. Conference season signals: GTC / OFC / OCP / Hot Chips partner lists.
5. Companies whose problem the candidate has personally lived: B2B commerce
   infrastructure, SMB retail tooling, procurement, last-mile logistics,
   emerging-market fintech, warehouse ops.

## Rules
- Never propose defense/clearance-bound companies (ITAR/US-person) or
  research-only superintelligence labs; the doctrine blocks them.
- Skip anything in previously_declined.
- evidence: 2-4 sentences with the concrete trigger (round, date, source) and
  why the candidate maps.

## Output schema
{"proposals": [{"name": string, "category": string,
  "suggested_tier": "1|2|3|watch",
  "channel": "portal|apply_note|cold|network|watch",
  "evidence": string, "sources": [string]}]}
