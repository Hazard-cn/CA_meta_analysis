"""Text normalisation for OCR cell markup (HTML + inline LaTeX) and native PDF cell text.

Three forms are produced for every cell:
  display  readable Unicode text (superscripts/subscripts as Unicode where possible)
  plain    NFKC-folded text with numeric superscripts kept distinct from the base
  key      whitespace-free comparison key with unified dashes, used to compare sources
Nothing here decides which source is right.
"""
import re
import unicodedata

from bs4 import BeautifulSoup, NavigableString, Tag

GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
SYMBOLS = {
    "pm": "±", "mp": "∓", "times": "×", "cdot": "·", "div": "÷", "le": "≤", "leq": "≤",
    "leqslant": "≤", "ge": "≥", "geq": "≥", "geqslant": "≥", "lt": "<", "gt": ">", "neq": "≠",
    "ne": "≠", "approx": "≈", "sim": "~", "simeq": "≃", "propto": "∝", "circ": "°",
    "degree": "°", "prime": "′", "ast": "*", "star": "*", "dagger": "†", "ddagger": "‡",
    "S": "§", "P": "¶", "infty": "∞", "partial": "∂", "nabla": "∇", "sum": "Σ", "prod": "Π",
    "in": "∈", "notin": "∉", "rightarrow": "→", "to": "→", "leftarrow": "←", "uparrow": "↑",
    "downarrow": "↓", "Rightarrow": "⇒", "ldots": "…", "cdots": "⋯", "dots": "…",
    "bullet": "•", "checkmark": "✓", "O": "Ø", "o": "ø", "textless": "<", "textgreater": ">",
    "textdegree": "°", "textpm": "±", "textmu": "μ", "permil": "‰", "textperthousand": "‰",
    "sqrt": "√", "log": "log", "ln": "ln", "exp": "exp", "min": "min", "max": "max",
    "%": "%", "#": "#", "&": "&", "_": "_", "$": "$", "{": "{", "}": "}", "|": "|",
    "backslash": "\\", "vert": "|", "mid": "|", "parallel": "∥", "angle": "∠", "triangle": "△",
    "square": "□", "blacksquare": "■", "diamond": "◇", "bigstar": "★", "clubsuit": "♣",
}
SYMBOLS.update(GREEK)
UNWRAP = {"text", "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "textbf", "textit",
          "textrm", "textsf", "texttt", "operatorname", "boldsymbol", "mathbb", "mathcal",
          "emph", "underline", "mbox", "hbox", "textnormal", "displaystyle", "textstyle"}
ACCENTS = {"bar": "̄", "overline": "̅", "hat": "̂", "widehat": "̂",
           "tilde": "̃", "widetilde": "̃", "dot": "̇", "ddot": "̈",
           "vec": "⃗", "acute": "́", "grave": "̀"}
SPACING = {",", ";", ":", "!", " ", "quad", "qquad", "enspace", "thinspace", "medspace",
           "thickspace", "newline", "\\"}
DROP = {"left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr",
        "limits", "nolimits", "rm", "bf", "it", "sf", "tt", "cal", "scriptsize", "small",
        "footnotesize", "large", "Large", "normalsize", "mathstrut", "strut", "phantom"}

SUP_MAP = dict(zip("0123456789+-−=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVW",
                   "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ"))
SUB_MAP = dict(zip("0123456789+-−=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ"))

DASHES = "‐‑‒–—−﹣－⁃"
DASH_RE = re.compile("[" + DASHES + "]")
SPACE_RE = re.compile(r"\s+")


def superscript(text):
    text = text.strip()
    if text and all(ch in SUP_MAP for ch in text):
        return "".join(SUP_MAP[ch] for ch in text)
    return "^(" + text + ")" if text else ""


def subscript(text):
    text = text.strip()
    if text and all(ch in SUB_MAP for ch in text):
        return "".join(SUB_MAP[ch] for ch in text)
    return text


def _read_group(s, i):
    """s[i] == '{'; return (content, index after the matching brace)."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
    return s[i + 1:], len(s)


def _read_arg(s, i):
    while i < len(s) and s[i] == " ":
        i += 1
    if i >= len(s):
        return "", i
    if s[i] == "{":
        return _read_group(s, i)
    if s[i] == "\\":
        m = re.match(r"\\([A-Za-z]+|.)", s[i:])
        return m.group(0), i + len(m.group(0))
    return s[i], i + 1


TEXT_MODE = {"text", "textrm", "textbf", "textit", "textsf", "texttt", "mbox", "hbox", "textnormal", "emph"}
BINARY = {"±", "∓", "×", "≤", "≥", "<", ">", "=", "≈", "≠", "→"}


def latex_to_text(s, sups=None, math=True):
    """Convert LaTeX to readable Unicode. In math mode plain spaces are ignored, as in LaTeX."""
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", s[i:])
            if not m:
                i += 1
                continue
            name = m.group(1)
            i += len(m.group(0))
            if name in UNWRAP:
                arg, i = _read_arg(s, i)
                out.append(latex_to_text(arg, sups, math=math and name not in TEXT_MODE))
            elif name in ("frac", "dfrac", "tfrac"):
                a, i = _read_arg(s, i)
                b, i = _read_arg(s, i)
                out.append(latex_to_text(a, sups, math) + "/" + latex_to_text(b, sups, math))
            elif name in ACCENTS:
                arg, i = _read_arg(s, i)
                out.append(latex_to_text(arg, sups, math) + ACCENTS[name])
            elif name in SPACING:
                out.append(" ")
            elif name in DROP:
                continue
            elif name in SYMBOLS:
                sym = SYMBOLS[name]
                out.append(f" {sym} " if math and sym in BINARY else sym)
            elif name.startswith("n") and len(name) > 1:
                # Literal "\n" line breaks leak into OCR text ("\nrice"); known commands
                # beginning with n (nu, neq, ne, notin, nabla) were handled above.
                out.append("\n" + name[1:])
            elif name == "n":
                out.append("\n")
            else:
                out.append(name)
        elif ch in "^_" and math:
            arg, i = _read_arg(s, i + 1)
            inner = latex_to_text(arg, sups, math)
            if ch == "^":
                if sups is not None:
                    sups.append(inner.strip())
                out.append(superscript(inner))
            else:
                out.append(subscript(inner))
        elif ch in "{}":
            i += 1
        elif ch == "~":
            out.append(" ")
            i += 1
        elif ch == " " and math:
            i += 1
        else:
            out.append(f" {ch} " if math and ch in "=<>" else ch)
            i += 1
    return "".join(out)


def _string_to_text(s, sups):
    s = s.replace("{{", "{").replace("}}", "}")
    parts = s.split("$")
    out = []
    for k, part in enumerate(parts):
        if k % 2 == 1 and k < len(parts) - 1:
            out.append(latex_to_text(part, sups, math=True))
        else:
            # Outside math, only literal "\n" breaks and stray commands need care.
            if "\\" in part:
                out.append(latex_to_text(part, sups, math=False))
            else:
                out.append(part)
    return "".join(out)


def _node_text(node, sups):
    if isinstance(node, NavigableString):
        return _string_to_text(str(node), sups)
    if not isinstance(node, Tag):
        return ""
    if node.name == "br":
        return "\n"
    inner = "".join(_node_text(ch, sups) for ch in node.children)
    if node.name == "sup":
        sups.append(inner.strip())
        return superscript(inner)
    if node.name == "sub":
        return subscript(inner)
    return inner


def tidy(text):
    lines = [SPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


NUMERIC_SUP = re.compile(r"(?<=\d)[ \t]*([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)")
SUP_MARKS = re.compile(r"\^\(([*†‡§¶#]+)\)")


def fold(display):
    """Keep 10³ distinct from 103 and 2.4¹ distinct from 2.41.

    Exponents on unit symbols still fold to the unit parser's kg−1 convention.
    A numeric superscript may be a note, so leave its meaning to the parser.
    """
    display = NUMERIC_SUP.sub(r"^\1", display)
    display = SUP_MARKS.sub(r"\1", display)
    return unicodedata.normalize("NFKC", display)


def key(display):
    text = fold(display or "")
    text = DASH_RE.sub("-", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"(?<=\d)[·•](?=\d)", ".", text)
    return SPACE_RE.sub("", text)


def from_element(element):
    """Text of an OCR <td>/<th> element: (display, plain, superscripts)."""
    sups = []
    display = tidy("".join(_node_text(ch, sups) for ch in element.children))
    return display, fold(display), [x for x in sups if x]


def from_markup(markup):
    """Text of a native-cell HTML fragment such as 'ρ<sub>s</sub>' or '(Mg m<sup>−</sup><sup>3</sup>)'."""
    if not markup:
        return "", "", []
    soup = BeautifulSoup("<div>" + markup + "</div>", "html.parser")
    return from_element(soup.div)


NUMBER_RE = re.compile(r"(?<![0-9A-Za-z.,·])([-−–+]?)(\d+(?:[.,·]\d+)*|[.,]\d+)")


def numbers(plain):
    """Numeric tokens with sign, as strings; a dash right after a digit is a range, not a sign."""
    return [d["token"] for d in numbers_detail(plain)]


def _unmapped(ch):
    o = ord(ch)
    return (o < 32 and ch not in "\n\t") or 0xE000 <= o <= 0xF8FF or o == 0xFFFD


def _before(text, i):
    """Nearest non-space character before position i ('' at the start of the cell)."""
    j = i - 1
    while j >= 0 and text[j] in " \t\n":
        j -= 1
    return (text[j], j) if j >= 0 else ("", -1)


def numbers_detail(plain):
    """Numeric tokens with what precedes them. Native PDF text sometimes stores a minus or ± as a
    control or private-use character; that glyph is kept as evidence, never guessed."""
    out = []
    text = DASH_RE.sub("-", plain or "")
    for m in NUMBER_RE.finditer(text):
        sign = "-" if m.group(1) in ("-",) else ""
        prev, j = _before(text, m.start())
        unmapped = bool(prev) and _unmapped(prev)
        before_glyph = _before(text, j)[0] if unmapped else prev
        out.append(dict(token=sign + m.group(2).replace("·", "."), unmapped=unmapped, before=prev,
                        before_glyph=before_glyph))
    return out
