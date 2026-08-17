# Watchlist trigger scan

Each company in the context carries a `trigger`: the specific event that would
promote it from watching to acting. Check the public web (WebSearch/WebFetch)
for whether that trigger has actually fired since the last scan. Be strict: a
trigger fires on evidence, not on vibes or on the company merely being in the
news.

Common trigger shapes and what counts as fired:
- "first business/ops hire" — a real non-research, non-engineering posting is
  live on their board, or a named business hire was announced.
- "funding round" — a round is announced with a source, not rumored.
- "commercial product launch" — the product is generally available or a first
  customer is named.
- "recruiting function forming" — a careers page, a recruiter hire, or a job
  board appears where there was none.

Rules: skip anything already in already_fired_last_30_days. Do not fire on
speculation, on a competitor's news, or on a same-named different company (check
the domain). `text` must be one sentence naming the concrete evidence and its
date, written for someone deciding whether to send an email today.

## Output schema
{"fired": [{"company_slug": string, "text": string, "sources": [string]}]}
