"""JD quality grading: page soup is not a job description.

The Amazon incident: the generic URL resolver stored 19KB of page scripts as
jd_text because it passed a bare length check. jd_present flipped true, the
no-JD clamp never applied, the model itself wrote "the visible excerpt is
mostly page scripts" — and still scored 9/10. A stored JD must therefore be
GRADED, and only 'full' text counts as having a JD anywhere in the engine.

Grades:
  full  — substantive job text with requirement-shaped content
  thin  — real prose but no requirements signal, or too short to judge from
  junk  — script/markup/navigation soup; treated as no JD at all
"""
import re

FULL_MIN_CHARS = 1200
THIN_MIN_CHARS = 200

# Signals that requirement-bearing job text is present.
_REQUIREMENT_SIGNAL = re.compile(
    r"qualifications|requirements|responsibilities|what you.ll (?:do|bring|need)|"
    r"about (?:the|this) role|who you are|minimum|preferred|experience (?:with|in)|"
    r"we are looking for|you will|skills", re.I)

# Application-form pages: the capture is a form, not a description. A
# greenhouse embed form once graded 'full' and its start-date dropdown
# supplied "verified" cohort evidence for a 10/10.
_FORM_TOKENS = re.compile(
    r"indicates a required field|apply for this job|first name|last name|"
    r"resume/cv|cover letter|how did you hear|drop files here|"
    r"autofill with linkedin", re.I)

# Signatures of script/style/navigation soup. The stylesheet patterns
# matter: a 30KB capture whose only script lines sat in the first 200 chars
# was 29KB of pure CSS classes, and diluted the script tokens below the
# density bar.
_JUNK_TOKENS = re.compile(
    r"function\s*\(|var\s+\w+\s*=|window\.|document\.|=>|</?\w+>|\{\s*\}|"
    r"dataLayer|gtag|cookie(?:s)? (?:policy|consent|settings)|utm_|"
    r"skip to (?:main )?content|©|all rights reserved|"
    r"[.#][\w-]+\s*\{|:\s*-?\d+px", re.I)


def grade(text: str) -> str:
    if not text:
        return "junk"
    stripped = text.strip()
    if len(set(m.group(0).lower() for m in
               _FORM_TOKENS.finditer(stripped))) >= 3:
        return "junk"
    junk_hits = len(_JUNK_TOKENS.findall(stripped))
    if len(stripped) < THIN_MIN_CHARS:
        # Short is not the same defect as soup: the fetch layer refuses junk
        # outright but stores thin, so a terse-but-real ATS description must
        # not be branded soup. Any junk token in so little text is damning.
        return "junk" if junk_hits else "thin"
    # Density, not raw count: long real JDs legitimately mention a cookie
    # banner once; soup hits every few dozen characters.
    density = junk_hits / max(len(stripped) / 1000, 1)
    if density > 3:
        return "junk"
    has_requirements = bool(_REQUIREMENT_SIGNAL.search(stripped))
    if len(stripped) >= FULL_MIN_CHARS and has_requirements:
        return "full"
    return "thin"


def is_usable(text: str) -> bool:
    """A JD counts as present only when it is full."""
    return grade(text) == "full"
