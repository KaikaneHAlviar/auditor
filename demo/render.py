"""Draw the README graphics: python demo/render.py RESULTS_FOLDER

RESULTS_FOLDER holds NAME.cmd, NAME.err, NAME.out and NAME.exit from real runs. Text is wrapped, never rewritten.
"""

from html import escape
from pathlib import Path
import re
import sys
import textwrap

IMAGES = Path(__file__).parents[1] / "docs" / "images"
INK, DIM, GREEN, AMBER, RED, BLUE = "#e6edf3", "#9aa7b4", "#5fd08a", "#f0b65a", "#ff8a80", "#86b7ff"
MONO = "ui-monospace, SFMono-Regular, Consolas, Menlo, monospace"
SANS = "system-ui, 'Segoe UI', Helvetica, Arial, sans-serif"


def frame(width, height, label, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="{escape(label, True)}">\n'
            f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="12" fill="#10161d" stroke="#35414d"/>\n'
            f"{body}\n</svg>\n")


def words(x, y, text, color=INK, size=15, font=SANS, extra=""):
    return f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-family="{font}" {extra}>{escape(text)}</text>'


def terminal(title, lines, label):
    step, parts = 21, [words(24, 30, title, DIM, 13)]
    parts.append('<line x1="0" y1="46" x2="960" y2="46" stroke="#35414d"/>')
    for n, (text, color) in enumerate(lines):
        parts.append(words(24, 74 + n * step, text, color, 14, MONO, 'xml:space="preserve"'))
    return frame(960, 74 + len(lines) * step + 6, label, "\n".join(parts))


def wrap(text, color, indent=""):
    return [(line, color) for line in textwrap.wrap(text, 108, initial_indent=indent, subsequent_indent=indent)] or [("", color)]


def session(folder, name):
    def read(kind):
        return (folder / f"{name}.{kind}").read_text(encoding="utf-8").strip()

    lines = wrap("> " + read("cmd"), BLUE)
    for line in read("err").splitlines():
        if "run folder" not in line:
            lines += wrap(line, DIM)
    lines.append(("", INK))
    heads = {"Approved": GREEN, "Changes requested": RED, "Needs the owner": AMBER}
    body = re.sub(r"<details>.*?</details>", "", read("out"), flags=re.S)
    for line in body.splitlines():
        plain = re.sub(r"\*\*|`", "", line).replace("&lt;", "<").strip()
        if not plain or plain.startswith("<!--"):
            continue
        if plain.startswith("## "):
            lines.append((plain[3:], heads[plain[3:]]))
        elif line.startswith("**"):
            lines.append(("", INK))
            lines += wrap(plain, AMBER)
        else:
            lines += wrap(plain, INK, "  " if plain.startswith("- ") else "")
    return [*lines, ("", INK), (read("exit"), DIM)]


def workflow():
    parts = ['<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
             'orient="auto-start-reverse"><path d="M0 0 10 5 0 10z" fill="#9aa7b4"/></marker></defs>']

    def box(x, y, title, one, two="", color="#4d5b68", width=170):
        parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="84" rx="8" fill="#1a232d" stroke="{color}" stroke-width="1.5"/>')
        middle = x + width / 2
        for dy, text, tint, size in ((28, title, INK, 16), (50, one, DIM, 13), (68, two, DIM, 13)):
            weight = ' font-weight="600"' if dy == 28 else ""
            parts.append(words(middle, y + dy, text, tint, size, SANS, f'text-anchor="middle"{weight}'))

    def path(points, color="#9aa7b4"):
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1.5" marker-end="url(#a)"/>')

    parts.append(words(24, 36, "ONE REVIEW", DIM, 12, SANS, 'letter-spacing="1.2"'))
    for x, title, one, two in ((24, "Claude", "opens a pull request", "and runs the auditor"),
                               (224, "Sandbox", "tests both commits,", "no network or files"),
                               (424, "Local model", "looks for defects, then", "checks each one again"),
                               (624, "GitHub checks", "waits for the", "results of CI"),
                               (824, "Fixed rules", "decide from the", "evidence")):
        box(x, 56, title, one, two)
    for x in (194, 394, 594, 794):
        path(f"{x},98 {x + 28},98")
    path("909,140 909,218")
    path("909,178 709,178 709,218")
    path("709,178 309,178 309,218")
    box(224, 220, "Changes requested", "a test, a check or a", "confirmed defect", RED)
    box(624, 220, "Approved", "everything was read", "and nothing failed", GREEN)
    box(824, 220, "Needs the owner", "any gap in the", "evidence", AMBER)
    path("224,262 109,262 109,142")
    parts.append(words(120, 196, "fix and push,", DIM, 13))
    parts.append(words(120, 213, "up to 3 rounds", DIM, 13))
    parts.append('<rect x="624" y="356" width="370" height="44" rx="8" fill="#1a232d" stroke="#86b7ff" stroke-width="1.5"/>')
    parts.append(words(809, 384, "You squash merge. The auditor cannot.", INK, 15, SANS, 'text-anchor="middle" font-weight="600"'))
    path("709,304 709,354")
    path("909,304 909,354")
    return frame(1018, 424, "Claude opens a pull request. The auditor tests both commits in a sandbox, a local model reviews the change, "
                            "GitHub checks finish, and fixed rules request changes, approve, or leave it to the owner, who merges.",
                 "\n".join(parts))


if __name__ == "__main__":
    IMAGES.mkdir(parents=True, exist_ok=True)
    (IMAGES / "workflow.svg").write_text(workflow(), encoding="utf-8", newline="\n")
    if len(sys.argv) > 1:
        results = Path(sys.argv[1])
        for command in sorted(results.glob("*.cmd")):
            name = command.stem
            lines = session(results, name)
            verdict = next(text for text, _ in lines if text in ("Approved", "Changes requested", "Needs the owner"))
            (IMAGES / f"{name}.svg").write_text(terminal(f"auditor - {name}", lines, f"Terminal output of a real review: {verdict}"),
                                                encoding="utf-8", newline="\n")
