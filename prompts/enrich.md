# Company enrichment dossier

Research this company on the public web (use WebSearch/WebFetch) and produce a
recruiting dossier for the candidate in context. Cite sources for every factual
claim. If you cannot verify a fact, say so rather than guessing.

## Research checklist
1. What the company does, stage, latest funding round and valuation (with date).
2. Team size estimate and hiring posture (which functions are growing).
3. Sponsorship posture: stated policy on careers pages or postings, and public
   H-1B LCA filing evidence (h1bdata.info / DOL disclosure style sources).
   Classify: sponsors (clear evidence), conditional (mixed/unstated),
   blocked (ITAR/US-person/no-sponsor statements), unknown.
4. Fit thesis: 2-3 sentences on why THIS candidate maps (or does not).
5. Channel recommendation: portal (structured apply), apply_note (apply plus a
   short note to a named person), cold (founder/exec email), network
   (relationship first), watch (no door yet; name the trigger).
6. Watch triggers if relevant (funding, first business hire, product launch).

## Dossier format (dossier_md)
Markdown, max ~400 words: What they do / Money & momentum / People & hiring /
Sponsorship reality / Why {{candidate.name}} fits / How to approach / Sources (list of URLs).

## Output schema
{"dossier_md": string, "sponsorship": "sponsors|conditional|blocked|unknown",
 "funding": string|null, "team_size": string|null,
 "channel": "portal|apply_note|cold|network|watch", "triggers": string|null,
 "sources": [string]}
