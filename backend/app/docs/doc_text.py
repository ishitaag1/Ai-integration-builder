"""Turn prose documentation pages into headed sections and pull out quotable excerpts.

Used for facts that OpenAPI files usually omit (rate limits, auth setup, conventions).
Excerpts are quoted verbatim with their source URL; nothing is paraphrased or inferred here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


@dataclass
class Section:
    heading: str | None
    level: int
    text: str


def to_sections(content: bytes, content_type: str) -> list[Section]:
    text = content.decode("utf-8", errors="replace")
    if "html" in content_type:
        return _html_sections(text)
    return _markdown_sections(text)


def _markdown_sections(text: str) -> list[Section]:
    sections: list[Section] = []
    heading: str | None = None
    level = 0
    buf: list[str] = []
    in_code = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        m = None if in_code else _HEADING_RE.match(line)
        if m:
            if buf and "".join(buf).strip():
                sections.append(Section(heading, level, "\n".join(buf).strip()))
            heading, level, buf = m.group(2).strip(), len(m.group(1)), []
        else:
            buf.append(line)
    if buf and "".join(buf).strip():
        sections.append(Section(heading, level, "\n".join(buf).strip()))
    return sections


def _html_sections(html: str) -> list[Section]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    sections: list[Section] = []
    heading: str | None = None
    level = 0
    buf: list[str] = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "td", "th"]):
        if el.name in ("h1", "h2", "h3", "h4"):
            if buf:
                sections.append(Section(heading, level, "\n".join(buf).strip()))
            heading, level, buf = el.get_text(" ", strip=True), int(el.name[1]), []
        else:
            t = el.get_text(" ", strip=True)
            if t:
                buf.append(t)
    if buf:
        sections.append(Section(heading, level, "\n".join(buf).strip()))
    return sections


def find_sections(
    sections: list[Section],
    pattern: re.Pattern[str],
    *,
    max_sections: int = 4,
    max_chars: int = 1500,
    allow_body_matches: bool = True,
) -> list[Section]:
    """Sections about a topic. If any headings match, only those are used (a passing mention
    in another section's body is not a section *about* the topic); otherwise body matches,
    when allowed. Unheaded preamble text is ignored."""
    headed = [s for s in sections if s.heading]
    hits = [s for s in headed if pattern.search(s.heading or "")]
    if not hits and allow_body_matches:
        hits = [s for s in headed if pattern.search(s.text)]
    out = []
    for s in hits[:max_sections]:
        text = s.text if len(s.text) <= max_chars else s.text[:max_chars].rstrip() + " …"
        out.append(Section(s.heading, s.level, text))
    return out
