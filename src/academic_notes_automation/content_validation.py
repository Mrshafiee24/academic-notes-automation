"""Structural diagnostics only; never certify academic correctness."""

import re
from dataclasses import asdict, dataclass

from markdown_it import MarkdownIt


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    detail: str
    action: str


def validate_content(markdown: str, *, marker: str | None = None,
                     section: bool = False) -> list[dict]:
    issues: list[Issue] = []

    def add(code: str, detail: str, action: str, severity: str = "error") -> None:
        issues.append(Issue(severity, code, detail, action))

    if not isinstance(markdown, str) or not markdown.strip():
        add("EMPTY", "Response has no content", "Supply a complete response")
        return [asdict(issue) for issue in issues]
    try:
        markdown.encode("utf-8")
    except UnicodeError:
        add("ENCODING", "Response is not valid UTF-8", "Export as UTF-8")
        return [asdict(issue) for issue in issues]
    if "\x00" in markdown:
        add("NUL", "Response contains NUL characters", "Remove invalid characters")
    body = markdown.strip()
    if marker is not None:
        if not body.endswith("\n" + marker) or body.count(marker) != 1:
            add("INCOMPLETE", "Missing or misplaced section completion marker",
                "Complete the requested section and preserve its marker")
        else:
            body = body[:-len(marker)].rstrip()
    if not body:
        add("EMPTY", "Section body is empty", "Supply section content")
    if marker is not None and re.search(r"(?m)^ANA-END:", body):
        add("WRONG_SECTION", "Unexpected completion marker in section body",
            "Import only the response for the requested section")
    if re.match(r"(?is)^\s*(<!doctype\s+html|<html\b)", body):
        add("HTML_DOCUMENT", "Expected Markdown, not a complete HTML document",
            "Export the response as Markdown")
    tokens = MarkdownIt("commonmark", {"html": False}).parse(body)
    if section and len(tokens) == 1 and tokens[0].type == "fence":
        add("WRAPPED_RESPONSE", "Entire section is fenced as code",
            "Remove the outer code fence and supply the section body")
    if section and tokens and not any(token.type in {
            "paragraph_open", "list_item_open", "fence", "code_block", "blockquote_open"}
            for token in tokens):
        add("NO_BODY", "Section contains no explanatory body", "Add the missing section content")
    lines = body.splitlines()
    prose = []
    previous_heading = 2 if section else 0
    paragraphs = set()
    for token in tokens:
        if token.type == "fence":
            start, end = token.map
            fence = token.markup
            closing = re.sub(r"^\s*(?:>\s*)+", "", lines[end - 1]).strip()
            if (fence and (end <= start + 1 or not re.fullmatch(
                    re.escape(fence) + re.escape(fence[-1]) + "*", closing))):
                add("FENCE", "Unclosed fenced code block", "Close the code fence")
        elif token.type == "heading_open":
            level = int(token.tag[1:])
            if section and level < 3:
                add("HEADING_SCOPE", "Section headings must start at level three",
                    "Use level-three or deeper headings")
            if level > previous_heading + 1:
                add("HEADING_JUMP", "Heading level skips a parent level",
                    "Use consecutive heading levels", "warning")
            previous_heading = level
        elif token.type == "inline":
            # MarkdownIt unescapes backslash math delimiters in inline tokens.
            # Use original inline source, removing code spans before math checks.
            text = re.sub(r"(`+).*?\1", "", token.content, flags=re.DOTALL)
            prose.append(text)
            normalized = " ".join(text.split())
            if len(normalized) >= 80 and normalized in paragraphs:
                add("DUPLICATE", "Repeated paragraph", "Remove redundant content", "warning")
            paragraphs.add(normalized)
    # Heuristic: ignore code blocks and inline code, count unescaped math delimiters.
    text = "\n".join(prose)
    math_tokens = re.findall(r"(?<!\\)\\[()\[\]]|(?<!\\)\$\$|(?<![\\$])\$(?!\$)", text)
    pairs = {r"\(": r"\)", r"\[": r"\]"}
    expected = None
    for delimiter in math_tokens:
        if expected is not None and delimiter == expected:
            expected = None
        elif expected is None and delimiter in (*pairs, "$", "$$"):
            expected = pairs.get(delimiter, delimiter)
        else:
            add("MATH_DELIMITER", "Mismatched or nested math delimiters",
                "Review mathematical delimiters and escape literal currency signs")
            break
    else:
        if expected is not None:
            add("MATH_DELIMITER", "Unclosed mathematical expression",
                "Close the expression or escape literal currency signs")
    return [asdict(issue) for issue in issues]


def has_errors(issues: list[dict]) -> bool:
    return any(issue["severity"] == "error" for issue in issues)
