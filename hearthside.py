"""hearthside: the chat terminal for hobkin, the seat by the fire where you talk to it.

hobkin itself is one stdlib-only file, and its own chat is deliberately plain: lines in, output printed as it comes.
Install hearthside beside it (`pip install hearthside`) and `hobkin chat` uses this instead:

- an input editor that's yours: Enter sends, Alt+Enter (or Shift+Enter, where the terminal tells them apart, or
  Ctrl+J) starts a new line, a paste lands as one block you can edit before sending (a long one folded to a line,
  [pasted 30 lines], until it's sent), up arrow walks history; the box grows from two rows to eight;
- a divider above each message you send, so yours stand out;
- output appears above what you're typing and never through it;
- a status bar with what the agent's doing (a spinner while it works) and, on the right, what the program adds
  (hobkin's: the model, how full its context is, what's left of its rate limit);
- long lines wrapped between words, never inside one, wrapped rows lined up under their paragraph or list item;
- the /commands complete as you type, each with what it does beside it, and so do their arguments where the
  program offers them (hobkin's /model: a menu of your models, with their services and any rate limit);
- F1 shows the help; F2 goes round how much the chat shows (the program's /show: hobkin's talk, chores, tools,
  full);
- code blocks in what the agent says are coloured by their language;
- Tab completes file paths, from the folder you started in;
- PgUp scrolls the chat back in place, in colour, the input staying where it is (End or Esc comes back), and on
  past the top into the conversations before (where the program offers them: hobkin's, from before each
  compaction), loaded only as you reach them; Ctrl-F searches all of it, reaching back until it finds a match
  (n and N for the next and the one before), Esc or q to come back;
- where you joined is marked between the history and the chat (hobkin draws its agent's antlers there);
- tables the agent writes are lined up in columns, and list bullets tidied;
- a half-written message is kept: leave, or lose the connection, and it's there when you come back.

It isn't full-screen: your terminal's scrollback, search and copying all work as usual.

Like hobkin, it's the standard library only: no dependencies. The terminal is driven directly (raw mode, the key
codes terminals send, ANSI drawing); it's for POSIX terminals (Linux, macOS, WSL).

hearthside never imports hobkin. Anything that can hand it these callables can use it (see `chat`).
"""
from __future__ import annotations

import codecs
import os
import queue
import re
import select
import signal
import sys
import threading
import time
import unicodedata

try:
    import termios
except ImportError:                                      # pragma: no cover (not a POSIX terminal: the plain chat)
    termios = None

__version__ = "1.4.1"

HELP = "  {name} · Enter sends · Alt+Enter new line{f1} · PgUp back · Ctrl-F search · Ctrl-D leaves"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
HEADER_RE = re.compile(r"^(\d\d:\d\d(:\d\d)? \S+> |● \S+)")   # a new message starts ("14:02:11 s1> ...", "● s1 14:02"): any fence ends
TABLE_RE = re.compile(r"^\s*\|.*\|\s*$")                        # a Markdown table row
RULE_RE = re.compile(r"^\s*\|(\s*:?-{2,}:?\s*\|)+\s*$")          # its |---|---| line
BULLET_RE = re.compile(r"^(\s*)[-*] (?=\S)")                     # a list item
DIM, BOLD, REVERSE, OFF = "\x1b[2m", "\x1b[1m", "\x1b[7m", "\x1b[0m"
ACCENT = "\x1b[1;35m"                                            # the agent's colour: the prompt, the spinner
BAR = "\x1b[48;5;236m\x1b[38;5;250m"                             # the status bar: a quiet band under the input
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
HANG_RE = re.compile(r" *(?:[•*-] |\d{1,3}[.)] |▎ )")             # a list item or quote: its wrapped rows line up after it
ESC_WAIT = 0.05                                                  # a lone Esc is Esc after this long (else Alt+key)


# --- how wide text is on screen ---------------------------------------------------------------------------------

def char_width(ch: str) -> int:
    """Columns a character takes in a terminal: 0 for controls, combining marks and joiners, 2 for wide (CJK,
    most emoji), else 1. From the Unicode tables Python carries (unicodedata)."""
    o = ord(ch)
    if o < 32 or 0x7F <= o < 0xA0:
        return 0
    if o in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF) or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF:
        return 0                                         # zero-width spaces and joiners, variation selectors
    if 0x1160 <= o <= 0x11FF:                            # a Hangul syllable's vowel and final parts
        return 0
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def cwidth(text: str) -> int:
    """Columns `text` takes (its ANSI colour codes take none)."""
    return sum(char_width(c) for c in ANSI_RE.sub("", text))


def wrap(text: str, width: int, first: int = 0) -> list[tuple[int, int]]:
    """Where `text` (plain) breaks into rows of at most `width` columns, the first row already `first` columns in:
    [(start, end)] indices. A wide character never straddles a row's end. Always at least one row."""
    rows, start, col = [], 0, first
    for i, ch in enumerate(text):
        w = char_width(ch)
        if col + w > width and i > start:
            rows.append((start, i))
            start, col = i, 0
        col += w
    rows.append((start, len(text)))
    return rows


def wrap_words(line: str, width: int) -> list[str]:
    """A coloured line cut into rows of at most `width` columns at spaces (a word longer than a row is cut), each
    row after the first indented like the line (or, for a list item or a quote, lined up after its marker), and
    carrying the colours that were on where it starts. Never left to the terminal: it breaks words anywhere."""
    chars, pos, i = [], [], 0
    while i < len(line):
        m = ANSI_RE.match(line, i)
        if m:
            i = m.end()
            continue
        chars.append(line[i])
        pos.append(i)
        i += 1
    plain = "".join(chars)
    if sum(char_width(c) for c in plain) <= width:
        return [line]
    lead = len(plain) - len(plain.lstrip(" "))
    marker = HANG_RE.match(plain)
    hang = min(len(marker.group(0)) if marker else lead, width // 2)
    spans, s, first = [], 0, True
    while s < len(plain):
        room, col, j, space = width - (0 if first else hang), 0, s, -1
        while j < len(plain):
            w = char_width(plain[j])
            if col + w > room:
                break
            if plain[j] == " " and j > s and (not first or j > lead):
                space = j
            col += w
            j += 1
        if j >= len(plain):
            spans.append((s, len(plain)))
            break
        end = space if space > s else max(j, s + 1)
        spans.append((s, end))
        s, first = end, False
        while s < len(plain) and plain[s] == " ":
            s += 1
    rows = []
    for k, (a, b) in enumerate(spans):
        start, stop = (0 if k == 0 else pos[a]), (pos[b] if b < len(pos) else len(line))
        on = ""
        for m in ANSI_RE.finditer(line, 0, start):           # the colours on where this row starts
            code = m.group(0)
            if code.endswith("m"):
                on = "" if code in ("\x1b[0m", "\x1b[m") else on + code
        rows.append((" " * hang if k else "") + (on if k else "") + line[start:stop] + OFF)
    return rows


# --- code in colour: a small highlighter for the languages agents write ---------------------------------------------

K, S, C, N, B, T = "\x1b[35m", "\x1b[32m", "\x1b[90m", "\x1b[36m", "\x1b[33m", "\x1b[34m"   # keyword string comment number builtin tag/key
FG = "\x1b[39m"

PY_KW = ("False None True and as assert async await break class continue def del elif else except finally for from "
         "global if import in is lambda nonlocal not or pass raise return try while with yield match case")
JS_KW = ("async await break case catch class const continue debugger default delete do else export extends finally "
         "for from function if import in instanceof let new of return static super switch this throw try typeof var "
         "void while with yield interface type enum implements private public protected readonly as")
C_KW = ("auto break case char const continue default do double else enum extern float for goto if inline int long "
        "register return short signed sizeof static struct switch typedef union unsigned void volatile while "
        "bool class namespace template typename public private protected virtual override new delete this throw "
        "try catch using nullptr true false null final abstract extends implements import package interface "
        "boolean byte string var let func go chan defer select map range type struct fn impl trait mut pub use mod "
        "crate self Self match loop where move async await dyn ref as in")
SH_KW = ("if then else elif fi for while until do done case esac in function return export local readonly unset "
         "set shift source alias break continue exit trap declare")
SQL_KW = ("select from where and or not insert into values update set delete create table index view drop alter "
          "add join left right inner outer full on as group by order having limit offset union all distinct case "
          "when then else end is null primary key foreign references default with begin commit rollback returning")
RB_KW = ("def end if elsif else unless while until for in do return class module self nil true false and or not "
         "begin rescue ensure yield then when case require local function repeat break")
LANGS = {}                                               # name -> (keywords, line comment, block comment, string quotes, triple quotes)
for names, spec in (
        ("python py python3 py3 sage", (PY_KW, "#", None, "'\"", True)),
        ("javascript js jsx typescript ts tsx mjs cjs node", (JS_KW, "//", ("/*", "*/"), "'\"`", False)),
        ("c h cpp c++ cc hpp cxx java cs csharp c# go golang rust rs swift kotlin kt scala dart php objc "
         "objective-c groovy", (C_KW, "//", ("/*", "*/"), "'\"", False)),
        ("bash sh shell zsh fish ksh console shell-session shellsession sh-session terminal powershell ps1 "
         "dockerfile docker makefile make", (SH_KW, "#", None, "'\"", False)),
        ("sql sqlite postgres postgresql mysql plsql", (SQL_KW, "--", ("/*", "*/"), "'", False)),
        ("ruby rb lua perl pl r elixir ex", (RB_KW, "#", None, "'\"", False)),
        ("yaml yml toml ini cfg conf properties env dotenv", ("true false null yes no on off", "#", None, "'\"", False)),
        ("css scss sass less", ("", None, ("/*", "*/"), "'\"", False))):
    for n in names.split():
        LANGS[n] = (frozenset(spec[0].split()) | frozenset(spec[0].upper().split()) if n in ("sql", "sqlite", "postgres",
                    "postgresql", "mysql", "plsql") else frozenset(spec[0].split()),) + spec[1:]
LANGS.update({n: "json" for n in "json jsonc json5 jsonl geojson".split()})
LANGS.update({n: "diff" for n in "diff patch udiff".split()})
LANGS.update({n: "markup" for n in "html htm xml svg xhtml vue".split()})
WORD_RE = re.compile(r"[A-Za-z_$][\w$]*|\d[\w.]*")


def paint_code(line: str, lang, state: str | None) -> tuple[str, str | None]:
    """A line of code in colour, by its language; `state` carries an unfinished block comment or string from the
    line before (and is returned for the next)."""
    if lang == "diff":
        colour = (S if line.startswith("+") and not line.startswith("+++") else
                  "\x1b[31m" if line.startswith("-") and not line.startswith("---") else
                  N if line.startswith("@@") else BOLD if line.startswith(("diff ", "+++", "---", "index ")) else "")
        return (colour + line + OFF if colour else line), None
    if lang == "markup":
        out = re.sub(r"(<!--.*?-->)", C + r"\1" + FG, line)
        out = re.sub(r"(</?[\w:-]+)", T + r"\1" + FG, out)
        return re.sub(r'("[^"]*")', S + r"\1" + FG, out), None
    if lang == "json":
        out = re.sub(r'("(?:[^"\\]|\\.)*")(\s*:)', T + r"\1" + FG + r"\2", line)
        out = re.sub(r'(:\s*|\[\s*|,\s*)("(?:[^"\\]|\\.)*")', r"\1" + S + r"\2" + FG, out)
        return re.sub(r"\b(true|false|null|-?\d[\d.eE+-]*)\b", B + r"\1" + FG, out), None
    keywords, line_comment, block, quotes, triple = lang
    out, i, n = [], 0, len(line)
    if state:                                            # inside a block comment or a multi-line string
        end = line.find(state)
        colour = C if block and state == block[1] else S
        if end < 0:
            return colour + line + FG, state
        out.append(colour + line[:end + len(state)] + FG)
        i, state = end + len(state), None
    while i < n:
        ch = line[i]
        if block and line.startswith(block[0], i):
            end = line.find(block[1], i + len(block[0]))
            if end < 0:
                out.append(C + line[i:] + FG)
                return "".join(out), block[1]
            out.append(C + line[i:end + len(block[1])] + FG)
            i = end + len(block[1])
        elif line_comment and line.startswith(line_comment, i) and (line_comment != "#" or i == 0 or line[i - 1] in " \t;"):
            out.append(C + line[i:] + FG)
            break
        elif triple and line.startswith(ch * 3, i) and ch in quotes:
            end = line.find(ch * 3, i + 3)
            if end < 0:
                out.append(S + line[i:] + FG)
                return "".join(out), ch * 3
            out.append(S + line[i:end + 3] + FG)
            i = end + 3
        elif ch in quotes:
            j = i + 1
            while j < n and line[j] != ch:
                j += 2 if line[j] == "\\" else 1
            out.append(S + line[i:j + 1] + FG)
            i = j + 1
        elif ch == "@" and i + 1 < n and line[i + 1].isalpha() and not line[:i].strip():   # a decorator or annotation
            m = WORD_RE.match(line, i + 1)
            out.append(B + "@" + m.group() + FG)
            i = m.end()
        elif ch == "$" and line_comment == "#" and i + 1 < n and (line[i + 1] in "{(" or line[i + 1].isalnum() or line[i + 1] == "_"):
            m = re.compile(r"\$(\{[^}]*\}|\(|\w+)").match(line, i)
            out.append(B + m.group() + FG)
            i = m.end()
        else:
            m = WORD_RE.match(line, i) if (ch.isalnum() or ch in "_$") and (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")) else None
            if m:
                word = m.group()
                out.append(N + word + FG if word[0].isdigit() else K + word + FG if word in keywords else word)
                i = m.end()
            else:
                out.append(ch)
                i += 1
    return "".join(out), state


def lexer_for(name: str):
    """The highlighter's settings for a fence's language, or None when it doesn't know it (left uncoloured)."""
    return LANGS.get(name.lower()) if name else None


class Painter:
    """Colours the code blocks in output lines by their fence's language; everything else passes as it is."""

    def __init__(self):
        self.lexer, self.fenced, self.state = None, False, None

    def __call__(self, line: str) -> str:
        plain = ANSI_RE.sub("", line)
        head = HEADER_RE.match(plain)
        if head:                                       # a message starting with its fence: "14:02 s1> ```bash"
            self.fenced, plain = False, plain[head.end():]
        if plain.lstrip().startswith("```"):
            self.fenced = not self.fenced
            if self.fenced:
                self.lexer, self.state = lexer_for(plain.strip()[3:].strip().split(" ")[0]), None
            return line
        if self.fenced:
            if self.lexer is None:
                return line
            out, self.state = paint_code(plain, self.lexer, self.state)
            return out
        return BULLET_RE.sub(lambda m: m.group(1) + "• ", line, count=1)

    def feed(self, lines: list[str], width: int = 100) -> list[str]:
        """Lines as they're shown: each painted, and a Markdown table (outside code) lined up in columns, when
        its rows came together and it fits `width`; otherwise as it was written."""
        out, table = [], []
        for line in lines + [None]:                  # None: the end, flushing a table still being collected
            plain = ANSI_RE.sub("", line) if line is not None else ""
            if line is not None and not self.fenced and TABLE_RE.match(plain) and not HEADER_RE.match(plain):
                table.append(plain)
                continue
            if table:
                out += table_lines(table, width)
                table = []
            if line is not None:
                out.append(self(line))
        return out


def table_lines(rows: list[str], width: int) -> list[str]:
    """A Markdown table, lined up: cells padded to their column's width (wide characters counted as two), the
    header bold, its rule drawn. As written if it's ragged or too wide for the terminal."""
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows if not RULE_RE.match(r)]
    ruled = any(RULE_RE.match(r) for r in rows)
    if len({len(r) for r in cells}) != 1:
        return rows
    widths = [max(cwidth(r[i]) for r in cells) for i in range(len(cells[0]))]
    if sum(widths) + 3 * len(widths) + 1 > width:
        return rows
    fmt = lambda r: "│ " + " │ ".join(c + " " * (w - cwidth(c)) for c, w in zip(r, widths)) + " │"
    out = []
    for i, r in enumerate(cells):
        out.append(BOLD + fmt(r) + OFF if i == 0 and ruled else fmt(r))
        if i == 0 and ruled:
            out.append("├" + "┼".join("─" * (w + 2) for w in widths) + "┤")
    return out


# --- the keyboard: what terminals send, as keys ---------------------------------------------------------------------

TILDE = {"1": "home", "2": "insert", "3": "delete", "4": "end", "5": "pageup", "6": "pagedown", "7": "home", "8": "end",
         "11": "f1", "12": "f2", "13": "f3", "14": "f4", "15": "f5", "17": "f6", "18": "f7", "19": "f8", "20": "f9",
         "21": "f10", "23": "f11", "24": "f12"}
LETTER = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end", "Z": "s-tab",
          "P": "f1", "Q": "f2", "R": "f3", "S": "f4", "E": "begin", "M": "enter"}
CONTROL = {"\r": "enter", "\n": "c-j", "\t": "tab", "\x7f": "backspace", "\x08": "backspace", "\x00": "c-space"}
CSI_RE = re.compile(r"\x1b\[([0-9;:<=>?]*)([\x20-\x2f]*)([\x40-\x7e])")
PASTE_END = "\x1b[201~"


def modifier(params: list[str]) -> str:
    """The modifier prefix a key code's second parameter means: 2 Shift, 3 Alt, 5 Ctrl, and their sums."""
    try:
        m = int(params[1].split(":")[0]) - 1 if len(params) > 1 and params[1] else 0
    except ValueError:
        return ""
    return ("c-" if m & 4 else "") + ("a-" if m & 2 else "") + ("s-" if m & 1 else "")


def keycode(code: int, mod: str) -> tuple[str, str] | None:
    """A key named by its code (CSI u, or xterm's modifyOtherKeys): Enter, Tab, Esc, Backspace or a character."""
    named = {13: "enter", 9: "tab", 27: "escape", 127: "backspace", 8: "backspace"}.get(code)
    if named:
        return ("key", mod + named)
    if 32 <= code < 0x110000:
        ch = chr(code)
        return ("key", mod + ch.lower()) if mod and mod != "s-" else ("text", ch)
    return None


class Decoder:
    """Turns what a terminal sends into keys: ("text", "abc"), ("key", "enter" / "c-a" / "a-enter" / "s-enter" /
    "up" / "c-left" / "pageup" / "f1" / "escape"...), ("paste", "the pasted text"). Sequences split across reads
    wait for the rest; a lone Esc waits too, until `feed(final=True)` says the pause after it was long enough."""

    def __init__(self):
        self.buf, self.pasting = "", None

    @property
    def pending(self) -> bool:
        return bool(self.buf) or self.pasting is not None

    def feed(self, text: str = "", final: bool = False) -> list[tuple[str, str]]:
        self.buf += text
        out = []
        while self.buf:
            if self.pasting is not None:             # a bracketed paste: everything up to its end, as it is
                end = self.buf.find(PASTE_END)
                if end < 0:
                    keep = max(0, len(self.buf) - len(PASTE_END) + 1)
                    self.pasting += self.buf[:keep]
                    self.buf = self.buf[keep:]
                    break
                text = (self.pasting + self.buf[:end]).replace("\r\n", "\n").replace("\r", "\n")
                out.append(("paste", text))
                self.buf, self.pasting = self.buf[end + len(PASTE_END):], None
                continue
            ch = self.buf[0]
            if ch == "\x1b":
                took = self.escape(out, final)
                if took is None:                     # incomplete: wait for more
                    break
                self.buf = self.buf[took:]
            elif ch in CONTROL:
                out.append(("key", CONTROL[ch]))
                self.buf = self.buf[1:]
            elif ord(ch) < 32:
                out.append(("key", "c-" + chr(ord(ch) + 96)))
                self.buf = self.buf[1:]
            else:
                m = re.match(r"[^\x00-\x1f\x7f\x1b]+", self.buf)
                out.append(("text", m.group()))
                self.buf = self.buf[m.end():]
        return out

    def escape(self, out: list, final: bool) -> int | None:
        """One escape sequence at the start of the buffer: how many characters it took (None: not all here yet)."""
        b = self.buf
        if len(b) == 1:
            if final:
                out.append(("key", "escape"))
                return 1
            return None
        nxt = b[1]
        if nxt == "[":
            if b.startswith("\x1b[[") :                  # the Linux console's F1-F5: ESC [ [ A..E
                if len(b) < 4:
                    return None if not final else self.alt(out, "[")
                out.append(("key", {"A": "f1", "B": "f2", "C": "f3", "D": "f4", "E": "f5"}.get(b[3], "unknown")))
                return 4
            m = CSI_RE.match(b)
            if not m:
                if re.fullmatch(r"\x1b\[[0-9;:<=>?\x20-\x2f]*", b) and not final:
                    return None
                return self.alt(out, "[")
            params, final_ch = m.group(1).split(";"), m.group(3)
            mod = modifier(params)
            if final_ch == "~":
                if params[0] == "200":
                    self.pasting = ""
                elif params[0] == "27" and len(params) >= 3 and params[2].isdigit():   # modifyOtherKeys
                    k = keycode(int(params[2]), modifier(params))
                    if k:
                        out.append(k)
                elif params[0] in TILDE:
                    out.append(("key", mod + TILDE[params[0]]))
            elif final_ch == "u" and params[0].split(":")[0].isdigit():                 # CSI u (kitty, WezTerm, foot)
                k = keycode(int(params[0].split(":")[0]), mod)
                if k:
                    out.append(k)
            elif final_ch in LETTER and not m.group(1).startswith(("<", "?")):
                out.append(("key", mod + LETTER[final_ch]))
            # anything else (focus, mouse, replies to queries) is ignored
            return m.end()
        if nxt == "O":                                   # SS3: F1-F4 and the keypad's arrows
            if len(b) < 3:
                return None if not final else self.alt(out, "O")
            out.append(("key", LETTER.get(b[2], "unknown")))
            return 3
        if nxt == "\x1b":
            out.append(("key", "escape"))
            return 1
        return self.alt(out, nxt)

    def alt(self, out: list, ch: str) -> int:
        """Esc then a key: that key with Alt (as terminals send Alt+key, and Alt+Enter)."""
        if ch in CONTROL:
            out.append(("key", "a-" + CONTROL[ch]))
        elif ord(ch) < 32:
            out.append(("key", "a-c-" + chr(ord(ch) + 96)))
        else:
            out.append(("key", "a-" + ch))
        return 2


# --- terminals: the real one, and a pipe for tests and other programs ------------------------------------------------

class Terminal:
    """This process's terminal: input in raw mode (keys as they're pressed, nothing echoed, Ctrl-C and Ctrl-Z as
    keys), bracketed paste on, everything restored on stop. `fin`/`fout` are file descriptors."""

    def __init__(self, fin: int = 0, fout: int = 1):
        self.fin, self.fout = fin, fout
        self.saved = None
        self.text = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def start(self):
        if termios is not None and os.isatty(self.fin):
            self.saved = termios.tcgetattr(self.fin)
            raw = termios.tcgetattr(self.fin)
            raw[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR | termios.IXON)
            raw[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
            raw[6][termios.VMIN], raw[6][termios.VTIME] = 1, 0
            termios.tcsetattr(self.fin, termios.TCSANOW, raw)
        self.write("\x1b[?2004h")

    def stop(self):
        self.write("\x1b[?2004l\x1b[?25h")
        if self.saved is not None:
            termios.tcsetattr(self.fin, termios.TCSANOW, self.saved)
            self.saved = None

    def read(self, timeout: float) -> str | None:
        """What's been typed, waiting up to `timeout` seconds: "" if nothing, None when the input has closed."""
        try:
            ready = select.select([self.fin], [], [], timeout)[0]
        except InterruptedError:
            return ""
        if not ready:
            return ""
        data = os.read(self.fin, 4096)
        return self.text.decode(data) if data else None

    def write(self, text: str):
        data = text.encode("utf-8", "replace")
        while data:
            try:
                data = data[os.write(self.fout, data):]
            except InterruptedError:
                continue

    def size(self) -> tuple[int, int]:
        try:
            s = os.get_terminal_size(self.fout)
            return max(20, s.columns), max(5, s.lines)
        except OSError:
            return 100, 30


class Pipe:
    """A terminal with no terminal: keys go in with `send()` (`close()` is the connection dropping), everything drawn
    collects in `out`. For tests, and for driving the chat from another program."""

    def __init__(self, cols: int = 100, rows: int = 30):
        self.keys, self.cols, self.rows = queue.Queue(), cols, rows
        self.out, self.lock = [], threading.Lock()

    def send(self, text: str):
        self.keys.put(text)

    def close(self):
        self.keys.put(None)

    def start(self):
        pass

    def stop(self):
        pass

    def read(self, timeout: float) -> str | None:
        try:
            return self.keys.get(timeout=timeout)
        except queue.Empty:
            return ""

    def write(self, text: str):
        with self.lock:
            self.out.append(text)

    def size(self) -> tuple[int, int]:
        return self.cols, self.rows

    def written(self) -> str:
        with self.lock:
            return "".join(self.out)


class Keys:
    """Keys from a terminal: `next(timeout)` -> the next key, None if none came in time; EOFError when the input has
    closed. A lone Esc becomes Esc after a short pause (sooner, it's Alt with the key after it)."""

    def __init__(self, term):
        self.term, self.decoder, self.ready = term, Decoder(), []

    def next(self, timeout: float):
        if self.ready:
            return self.ready.pop(0)
        deadline = time.monotonic() + timeout
        while True:
            wait = ESC_WAIT if self.decoder.pending else max(0.0, deadline - time.monotonic())
            got = self.term.read(wait)
            if got is None:
                if self.decoder.pending:
                    self.ready += self.decoder.feed(final=True)
                    if self.ready:
                        return self.ready.pop(0)
                raise EOFError
            self.ready += self.decoder.feed(got) if got else (self.decoder.feed(final=True) if self.decoder.pending else [])
            if self.ready:
                return self.ready.pop(0)
            if time.monotonic() >= deadline and not self.decoder.pending:
                return None


# --- the input: an editor, its history, and what can complete it ----------------------------------------------------

class History:
    """Sent messages, oldest first, kept in a file (each entry: a "# time" line, then its lines each after "+": the
    format earlier hearthsides wrote, so their histories carry on)."""

    def __init__(self, path: str | None):
        self.path, self.entries = path, []
        if not path:
            return
        try:
            if not os.path.exists(path):
                open(path, "a").close()
            os.chmod(path, 0o600)
            lines = []
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("+"):
                        lines.append(line[1:].rstrip("\n"))
                    elif lines:
                        self.entries.append("\n".join(lines))
                        lines = []
            if lines:
                self.entries.append("\n".join(lines))
        except OSError:
            self.path = None

    def add(self, text: str):
        if not text.strip() or (self.entries and self.entries[-1] == text):
            return
        self.entries.append(text)
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write("\n# " + time.strftime("%Y-%m-%d %H:%M:%S") + "\n" + "".join("+" + ln + "\n" for ln in text.split("\n")))
            except OSError:
                pass


class Editor:
    """The message being written: its text, the cursor (an index into it), and the history it can walk."""

    def __init__(self, history: History, text: str = ""):
        self.history, self.text, self.cursor = history, text, len(text)
        self.at, self.saved = len(history.entries), ""   # where in the history (len: the message being written)

    def set(self, text: str, cursor: int | None = None):
        self.text, self.cursor = text, len(text) if cursor is None else cursor

    def insert(self, s: str):
        self.text = self.text[:self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)

    def step(self, i: int, d: int) -> int:
        """One character along from `i` (d = 1 or -1), passing over marks and joiners that belong to it."""
        i += d
        while 0 < i < len(self.text) and char_width(self.text[i]) == 0 and self.text[i] != "\n":
            i += d
        return max(0, min(len(self.text), i))

    def backspace(self):
        if self.cursor:
            j = self.step(self.cursor, -1)
            self.text, self.cursor = self.text[:j] + self.text[self.cursor:], j

    def delete(self):
        if self.cursor < len(self.text):
            j = self.step(self.cursor, 1)
            self.text = self.text[:self.cursor] + self.text[j:]

    def left(self):
        self.cursor = self.step(self.cursor, -1)

    def right(self):
        self.cursor = self.step(self.cursor, 1)

    def line_start(self) -> int:
        return self.text.rfind("\n", 0, self.cursor) + 1

    def line_end(self) -> int:
        e = self.text.find("\n", self.cursor)
        return len(self.text) if e < 0 else e

    def home(self):
        self.cursor = self.line_start()

    def end(self):
        self.cursor = self.line_end()

    def word_left(self) -> int:
        i = self.cursor
        while i > 0 and not self.text[i - 1].isalnum():
            i -= 1
        while i > 0 and self.text[i - 1].isalnum():
            i -= 1
        return i

    def word_right(self) -> int:
        i, n = self.cursor, len(self.text)
        while i < n and not self.text[i].isalnum():
            i += 1
        while i < n and self.text[i].isalnum():
            i += 1
        return i

    def kill(self, a: int, b: int):
        a, b = min(a, b), max(a, b)
        self.text, self.cursor = self.text[:a] + self.text[b:], a

    def vertical(self, d: int) -> bool:
        """Up (-1) or down (1) a line of the message, keeping the column; False at the first or last line."""
        start = self.line_start()
        col = cwidth(self.text[start:self.cursor])
        if d < 0:
            if start == 0:
                return False
            prev = self.text.rfind("\n", 0, start - 1) + 1
            target, stop = prev, start - 1
        else:
            end = self.line_end()
            if end == len(self.text):
                return False
            target = end + 1
            stop = self.text.find("\n", target)
            stop = len(self.text) if stop < 0 else stop
        w, i = 0, target
        while i < stop and w + char_width(self.text[i]) <= col:
            w += char_width(self.text[i])
            i += 1
        self.cursor = i
        return True

    def up(self):
        if not self.vertical(-1) and self.at > 0:        # at the top line: the message sent before
            if self.at == len(self.history.entries):
                self.saved = self.text
            self.at -= 1
            self.set(self.history.entries[self.at])

    def down(self):
        if not self.vertical(1) and self.at < len(self.history.entries):
            self.at += 1
            self.set(self.saved if self.at == len(self.history.entries) else self.history.entries[self.at])


class Completions:
    """At the start of a one-line message, the /commands (with what each does) and, after one, its arguments
    where the program offers them; anywhere, on Tab, the file path being typed. `complete(before, tab)` gives
    [(text, start, what it is)]: `text` replaces what's typed from `start` (counted back from the cursor)."""

    def __init__(self, commands: dict, arguments: dict):
        self.commands, self.arguments = commands, arguments

    def complete(self, typed: str, tab: bool = False) -> list[tuple[str, int, str]]:
        if typed.startswith("/") and "\n" not in typed:
            cmd, space, rest = typed.partition(" ")
            if not space:
                return [(w, -len(cmd), self.commands[w] or "") for w in sorted(self.commands) if w.startswith(cmd.lower())]
            if cmd.lower() in self.arguments and " " not in rest:
                try:
                    choices = list(self.arguments[cmd.lower()]())
                except Exception:                     # the program's list failing never breaks typing
                    choices = []
                low = rest.lower()
                return [(v, -len(rest), meta or "") for v, meta in choices
                        if v.lower().startswith(low) or (low and low in v.lower())]
        if tab:                                       # paths only on Tab: no menu popping up mid-sentence
            word = re.split(r"[\s`'\"(<\[]", typed)[-1]
            if word and ("/" in word or word.startswith(("~", "."))):
                return self.paths(word)
        return []

    @staticmethod
    def paths(word: str) -> list[tuple[str, int, str]]:
        """The files and folders `word` could go on to name (folders with a / after), from the current folder."""
        folder, base = os.path.split(word)
        where = os.path.expanduser(folder) if folder else "."
        try:
            names = sorted(os.listdir(where or "/"))
        except OSError:
            return []
        out = []
        for n in names:
            if n.startswith(base) and (base.startswith(".") or not n.startswith(".")):
                full = os.path.join(folder, n) if folder else n
                out.append((full + ("/" if os.path.isdir(os.path.join(where or "/", n)) else ""), -len(word), ""))
        return out


class Menu:
    """The completion menu under the input: its choices, which is picked, and the text from before picking."""

    def __init__(self, items, editor: Editor, tab: bool):
        self.items, self.pick, self.tab = items, -1, tab
        self.text, self.cursor = editor.text, editor.cursor
        self.start = editor.cursor + (items[0][1] if items else 0)

    def apply(self, editor: Editor, k: int):
        self.pick = k % len(self.items)
        word = self.items[self.pick][0]
        editor.set(self.text[:self.start] + word + self.text[self.cursor:], self.start + len(word))


# --- the screen: output above, the input (with its menu and status) at the bottom, never full-screen ----------------

INPUT_MIN, INPUT_MAX = 2, 8                          # the input box's height in rows: it grows with what you write
FOLD = 5                                             # a paste of this many lines or more shows as one line until it's sent


def divider(width: int) -> str:
    """The line above each message you send, so yours stand out among the agent's."""
    return DIM + "─" * max(10, min(width, 100)) + OFF


class Screen:
    """Draws the live area at the bottom of the terminal (the input, its menu, the status bar) and prints output
    above it. It wraps lines itself (never leaning on the terminal's own wrapping), so it always knows where the
    cursor is and can erase exactly what it drew."""

    def __init__(self, term, prompt: str = "> ", more: str = "  "):
        self.term, self.prompt, self.more = term, prompt, more
        self.lock = threading.RLock()
        self.row = 0                                     # the cursor's row within what was drawn (0 = the first)
        self.shown = False
        self.editor = self.menu = None
        self.status = None
        self.info = None                                 # the status bar's right-hand side (model, context, limits)
        self.busy = False                                # the agent's working: the spinner turns

    def layout(self, editor: Editor, menu: Menu | None, status: str | None, finished: bool = False):
        """The rows to draw, and the cursor's (row, column)."""
        cols, lines = self.term.size()
        width = cols - 1                                 # never the last column: no wrap the terminal does itself
        rows, crow, ccol = [], 0, 0
        pos = 0
        for n, line in enumerate(editor.text.split("\n")):
            lead = self.prompt if n == 0 else self.more
            pieces = wrap(line, width, cwidth(lead))
            c = editor.cursor - pos                      # the cursor, within this line (if it's in it)
            for k, (a, b) in enumerate(pieces):
                if 0 <= c <= len(line) and (a <= c < b or (k == len(pieces) - 1 and c == b)):
                    crow = len(rows)
                    ccol = (cwidth(lead) if k == 0 else 0) + cwidth(line[a:c])
                rows.append((lead if k == 0 else "") + line[a:b])
            pos += len(line) + 1
        if not finished:                                 # the box: two rows to eight, then it scrolls with the cursor
            if len(rows) > INPUT_MAX:
                top = min(max(0, crow - INPUT_MAX + 1), len(rows) - INPUT_MAX)
                rows, crow = rows[top:top + INPUT_MAX], crow - top
            rows += [""] * (INPUT_MIN - len(rows))
        extra = []
        if menu and menu.items and not finished:
            extra += self.menu_rows(menu, width)
        if status is not None and not finished:
            extra.append(self.bar(status, width))
        room = max(1, lines - 1)
        if len(rows) + len(extra) > room:                # too tall: the menu goes first, then input around the cursor
            extra = extra[-1:] if status is not None and not finished else []
            keep = max(1, room - len(extra))
            if len(rows) > keep:
                top = min(max(0, crow - keep + 1), len(rows) - keep)
                rows, crow = rows[top:top + keep], crow - top
        return rows + extra, crow, ccol

    def bar(self, status: str, width: int) -> str:
        """The status bar: a spinner while the agent works, what it's doing, and on the right the program's info
        (its model, how full its context is, what's left of its rate limit), on a quiet band the width of the
        screen. The info goes first when there isn't room for both."""
        spin = (SPIN[int(time.monotonic() * 10) % len(SPIN)] + " ") if self.busy else "· "
        left, right = f" {spin}{status}", (f"{self.info} " if self.info else "")
        if cwidth(left) + cwidth(right) + 2 > width:
            right = ""
        if cwidth(left) > width:
            left = left[:max(0, width - 1)] + "…"
        gap = max(0, width - cwidth(left) - cwidth(right))
        painted = left.replace(spin, (ACCENT if self.busy else "") + spin + OFF + BAR, 1) if self.busy else left
        return BAR + painted + " " * gap + "\x1b[38;5;245m" + right + OFF

    @staticmethod
    def menu_rows(menu: Menu, width: int, show: int = 6) -> list[str]:
        items = menu.items
        top = 0 if menu.pick < show else menu.pick - show + 1
        tw = min(max(cwidth(t) for t, _, _ in items), max(10, width // 2))
        out = []
        for i in range(top, min(len(items), top + show)):
            text, _, meta = items[i]
            line = " " + text[:tw] + " " * (tw - cwidth(text[:tw])) + "  "
            meta = meta[:max(0, width - cwidth(line) - 1)]
            out.append((REVERSE + line + meta + OFF) if i == menu.pick else (line + DIM + meta + OFF))
        if len(items) > show:
            out.append(DIM + f" ({len(items)} in all: Tab or the arrows go through them)" + OFF)
        return out

    def erase(self) -> str:
        if not self.shown:
            return ""
        self.shown = False
        return "\r" + (f"\x1b[{self.row}A" if self.row else "") + "\x1b[J"

    def draw(self, finished: bool = False):
        with self.lock:
            if self.editor is None:
                return
            rows, crow, ccol = self.layout(self.editor, self.menu, self.status, finished)
            out = "\x1b[?25l" + self.erase() + "\r\n".join(rows)
            if finished:
                self.term.write(out + "\r\n\x1b[?25h")
                return
            up = len(rows) - 1 - crow
            out += (f"\x1b[{up}A" if up else "") + "\r" + (f"\x1b[{ccol}C" if ccol else "") + "\x1b[?25h"
            self.term.write(out)
            self.row, self.shown = crow, True

    def above(self, lines: list[str]):
        """Print lines above the live area (which is drawn again under them)."""
        with self.lock:
            width = self.term.size()[0] - 1
            rows = [r for ln in lines for part in str(ln).split("\n") for r in wrap_words(part, width)]
            out = "\x1b[?25l" + self.erase() + "".join(r + "\x1b[0m\r\n" for r in rows)
            self.term.write(out)
            self.draw()

    def hide(self):
        with self.lock:
            self.term.write(self.erase())


# --- the scrollback view ---------------------------------------------------------------------------------------------

def wrap_colour(line: str, width: int) -> list[str]:
    """A coloured line cut into rows of `width` columns, each row carrying the colours that were on where it starts."""
    rows, cur, vis, on, i = [], "", 0, "", 0
    while i < len(line):
        m = ANSI_RE.match(line, i)
        if m:
            code = m.group(0)
            cur += code
            if code.endswith("m"):
                on = "" if code in ("\x1b[0m", "\x1b[m") else on + code
            i = m.end()
            continue
        w = char_width(line[i])
        if vis + w > width and vis:
            rows.append(cur + OFF)
            cur, vis = on, 0
        cur += line[i]
        vis += w
        i += 1
    rows.append(cur + OFF)
    return rows


class Earlier:
    """The conversations before the one on screen, fetched one at a time as you scroll (or search) past the top:
    earlier(n) -> (label, lines) for the n-th one back, or None when there are no more."""

    def __init__(self, earlier):
        self.fetch, self.n, self.done = earlier, 0, earlier is None

    def next(self) -> list[str] | None:
        """The next one back, as lines to put on top (a dim separator under it), or None when there are no more."""
        if self.done:
            return None
        try:
            got = self.fetch(self.n + 1)
        except Exception:
            got = None
        if not got:
            self.done = True
            return None
        self.n += 1
        label, lines = got
        return list(lines) + [DIM + (f"── ↑ {label} " if label else "") + "─" * 30 + OFF]


def scroll_inline(screen, term, keys, lines: list[str], earlier=None) -> None:
    """PgUp: the chat above the input scrolls back, in place and in colour (the input and status bar stay where they
    are). PgUp/PgDn and the arrows move; End, Esc, or PgDn at the bottom comes back; typing comes back and types.
    It draws over the screen, not into the terminal's own scrollback, and leaves the latest lines showing. Up at
    the top loads the conversation before (earlier), and the one before that, as far back as there is."""
    saved_status, screen.menu = screen.status, None
    hint = "scrolled back: PgUp/PgDn or the arrows · End or Esc to come back"
    screen.status = hint
    cols, height = term.size()
    older = Earlier(earlier)

    def rows_of(lines_):
        out = []
        for ln in Painter().feed(list(lines_), cols - 1):
            out += wrap_words(ln, cols - 1)
        return out
    rows = rows_of(lines)
    h = max(1, height - len(screen.layout(screen.editor, None, screen.status)[0]))
    # Less than two screens since the program last started afresh (right after a compaction, say): what was on the
    # screen a moment ago is mostly in the conversation before, so load it now rather than show a near-empty page
    # (and make PgUp find it on the second press). Still short with nothing older: keep it at the bottom, by the
    # input, as it was on the screen, not at the top over a screen of nothing.
    while len(rows) < 2 * h:
        more = older.next()
        if more is None:
            break
        rows = rows_of(more) + rows
    if older.n:
        screen.status = hint + f" · {older.n} earlier loaded"
    if len(rows) < h:
        rows = [""] * (h - len(rows)) + rows
    end = max(0, len(rows) - h)
    top = max(0, end - (h - 1))

    def paint(at):
        out = "\x1b[?25l" + screen.erase() + "\x1b[H"
        for r in range(h):
            out += (rows[at + r] if at + r < len(rows) else "") + OFF + "\x1b[K\r\n"
        term.write(out)
        screen.draw()
    try:
        while True:
            with screen.lock:
                paint(top)
            key = keys.next(0.5)
            if key is None:
                continue
            kind, name = key
            if name in ("pageup", "up", "home") and top == 0:          # at the top: the conversation before, if any
                more = older.next()
                if more is not None:
                    added = rows_of(more)
                    rows, top, end = added + rows, top + len(added), end + len(added)
                    screen.status = hint + f" · {older.n} earlier loaded"
                elif older.done:
                    screen.status = hint + " · that's the very beginning"
            if name == "pageup":
                top = max(0, top - (h - 1))
            elif name == "home":
                top = 0
            elif name == "pagedown":
                if top >= end:
                    break
                top = min(end, top + (h - 1))
            elif name == "up":
                top = max(0, top - 1)
            elif name == "down":
                top = min(end, top + 1)
            elif name in ("end", "escape"):
                break
            else:                                        # anything else: back to the chat, and the key does its job
                keys.ready.insert(0, key)
                break
    finally:
        with screen.lock:
            screen.status = saved_status
            paint(end)


def scrollback(lines: list[str], search: bool = False, width: int = 100, term=None, keys: Keys | None = None,
               earlier=None) -> None:
    """The conversation, full screen: PgUp/PgDn and the arrows scroll, Ctrl-F searches (Enter to stop there, n and
    N for the next and the one before), Esc or q goes back. Starts at the end, where you were. With `earlier`, the
    whole history: scrolling past the top loads the conversation before, and a search that runs out of matches going
    back loads older ones until it finds one (or there are no more)."""
    term = term or Terminal()
    keys = keys or Keys(term)
    clean = lambda ls: [ANSI_RE.sub("", ln) for ln in Painter().feed(list(ls), width)]    # tables lined up here too
    text = clean(lines)
    older = Earlier(earlier)

    def load() -> int:
        """The conversation before, on top: how many lines it added (0: no more)."""
        nonlocal text, wrapped_at
        more = older.next()
        if more is None:
            return 0
        added = clean(more)
        text, wrapped_at = added + text, None
        return len(added)
    query, typing, at = "", search, None                 # what's searched for, whether it's being typed, the match
    term.write("\x1b[?1049h\x1b[?25l")
    view, top, wrapped_at, grown, note, wrapped_w = None, None, None, False, "", width

    def rows_for(lines_, w):
        """(text, kind) per row, wrapped at `w`: kind is ("head", its header's length), ("code", 0) or ("", 0)."""
        out, fenced = [], False
        for ln in lines_:
            head = HEADER_RE.match(ln)
            if head:
                fenced = False
            body = ln[head.end():] if head else ln
            is_fence = body.lstrip().startswith("```")
            kind = "code" if fenced or is_fence else ""
            if is_fence:
                fenced = not fenced
            for k, row in enumerate(ANSI_RE.sub("", r) for r in wrap_words(ln, w)):   # between words, like the chat
                out.append((row, ("head", head.end()) if head and k == 0 else (kind, 0)))
        return out

    def back(start):
        """The nearest match above `start`, loading older conversations until there is one (or none are left):
        (row, a note for the bar). Rows are as they are after any loading."""
        nonlocal view, wrapped_at, top
        found = find(view, query, start, -1)
        searched = 0
        while found is None:
            added = load()
            if not added:
                return None, (" · not found in all history" if older.n or older.done else " · not found")
            searched += 1
            was = len(view)
            view, wrapped_at = rows_for(text, wrapped_w), wrapped_w
            shift = len(view) - was
            top = (top or 0) + shift
            found = find(view, query, shift, -1)        # only the new rows: the rest were searched already
        return found, (f" · found {searched} conversation{'s' if searched != 1 else ''} back" if searched else "")
    try:
        while True:
            cols, rows = term.size()
            w, h = cols - 1, rows - 1
            wrapped_w = w
            if wrapped_at != w:                          # (text, kind) per row: "head" (and its header's length), "code", ""
                was = len(view) if view is not None else None
                view = rows_for(text, w)
                if top is None:
                    top = max(0, len(view) - h)
                elif was is not None and grown:          # older lines came in on top: stay on what you were reading
                    top += len(view) - was
                    at = at + len(view) - was if at is not None else None
                grown = False
                wrapped_at = w
            top = max(0, min(top, max(0, len(view) - h)))
            out = ["\x1b[H"]
            for r in range(h):
                if top + r < len(view):
                    row, (kind, n) = view[top + r]
                    shown = mark(row, query) if query else row
                    shown = (BOLD + shown[:n] + OFF + shown[n:]) if kind == "head" and n > 0 and not query else \
                            (DIM + shown + OFF) if kind == "code" else shown
                    out.append(shown + "\x1b[K\r\n")
                else:
                    out.append("\x1b[K\r\n")
            loaded = f" · {older.n} earlier loaded" if older.n else ""
            bar = (f" Search{' all history' if earlier else ''}: {query}{note}" if typing else
                   " PgUp/PgDn · Ctrl-F search, n/N · Esc or q: back to the chat" + loaded + (f"   [{query}]{note}" if query else ""))
            out.append(REVERSE + bar[:w] + " " * max(0, w - cwidth(bar[:w])) + OFF)
            term.write("".join(out))
            key = keys.next(0.5)
            if key is None:
                continue
            kind, name = key
            if kind == "text" and len(name) > 1 and not typing:      # keys typed fast: one at a time
                keys.ready[:0] = [("text", ch) for ch in name[1:]]
                name = name[0]
            if typing:
                if kind in ("text", "paste"):
                    query += name.replace("\n", " ")
                elif name == "backspace":
                    query = query[:-1]
                elif name == "escape":
                    typing, query, at = False, "", None
                    continue
                elif name in ("enter", "c-j"):
                    typing = False
                    continue
                if query:                                # as you type: the nearest match above where you were
                    found, note = back(len(view) if at is None else at + 1)
                    if found is not None:
                        at, top = found, found - h // 2
                continue
            if name in ("escape", "q") or (kind == "text" and name == "q"):
                return
            if name in ("c-f",) or (kind == "text" and name == "/"):
                typing, query, at = True, "", top + h
            elif kind == "text" and name in ("n", "N") and query:
                start = at if at is not None else top + h
                found, note = back(start) if name == "n" else (find(view, query, start, 1), "")
                if found is not None:
                    at, top = found, found - h // 2
            elif name in ("pageup", "up", "home") and top <= 0 and load():   # past the top: the conversation before
                grown = True
            elif name == "pageup":
                top -= h - 1
            elif name == "pagedown":
                top += h - 1
            elif name == "up" or (kind == "text" and name == "k"):
                top -= 1
            elif name == "down" or (kind == "text" and name == "j"):
                top += 1
            elif name == "home" or (kind == "text" and name == "g"):
                top = 0
            elif name == "end" or (kind == "text" and name == "G"):
                top = len(view)
    finally:
        term.write("\x1b[?25h\x1b[?1049l")


def find(view, query: str, start: int, d: int):
    """The next row containing `query` (any case) from `start`, going up (d = -1) or down (d = 1); None if none."""
    q = query.lower()
    i = max(-1, min(len(view), start)) + d               # from just past either end, the first row in from it
    while 0 <= i < len(view):
        if q in view[i][0].lower():
            return i
        i += d
    return None


def mark(row: str, query: str) -> str:
    """`row` with each match of `query` (any case) shown in reverse."""
    return re.sub(re.escape(query), lambda m: REVERSE + m.group() + "\x1b[27m", row, flags=re.I)


# --- the chat -----------------------------------------------------------------------------------------------------------

def chat(name: str, recent: list[str], poll, send, *, status=None, history: str | None = None,
         commands=(), local: dict | None = None, arguments: dict | None = None, backlog=None,
         interval: float = 0.3, terminal=None, info=None, earlier=None, intro=None) -> None:
    """Talk to an agent until Ctrl-D.

    name     who you're talking to (shown in the help line)
    recent   lines to show first (they may carry ANSI colour)
    poll()   new output lines since the last call (called from a background thread every `interval` seconds)
    send(t)  send a message; `t` may hold newlines (a multi-line message is one message)
    status() what the agent's busy with, or None when it's waiting for you (the status bar)
    history  a file for input history (hearthside's own format: don't share one with readline)
    commands words to complete (/stop, /pause...), or {word: what it does}, shown beside it
    local    {"/word": fn(rest) -> str}: commands answered here and never sent; what fn returns is printed.
             "/help" here is also F1, and "/show" (how much it shows: called with "" for the next level) F2.
    arguments {"/word": fn() -> [(value, what it is)]}: what can follow that command, offered as a menu
    backlog() the whole conversation so far, as lines, for scrolling back (PgUp): default, what this chat has shown
    earlier(n) the n-th conversation before the one backlog() gives (1 = the one just before), as (label, lines), or
             None when there are no more: scrolling back past the top, or a search that runs out, loads them one
             at a time, so the whole history is there without being read until it's wanted
    intro()  drawn between the history and the chat, marking where you joined (hobkin's: the agent's antlers); the
             terminal is in its ordinary mode while it runs, so it can print and animate as it likes
    info()   a few words for the status bar's right-hand side (say, the model, how full its context is, what's
             left of its rate limit), or None; asked every couple of seconds
    terminal  where to draw and read keys (default: this process's terminal; `Pipe()` drives it without one)
    A message you've half written is kept beside the history file (HISTORY.draft) until it's sent or cleared.
    """
    local = {k.lower(): v for k, v in (local or {}).items()}
    commands = dict(commands) if isinstance(commands, dict) else {c: "" for c in commands}
    commands.update({c: commands.get(c, "") for c in local})
    if terminal is None and not (os.isatty(0) and os.isatty(1)):
        return plain(name, recent, poll, send, local)
    term = terminal or Terminal()
    paint = Painter()
    hist = History(history)
    completer = Completions({k.lower(): v for k, v in commands.items()}, {k.lower(): v for k, v in (arguments or {}).items()})
    draft_file = history + ".draft" if history else None

    def draft(text=None):
        """The half-written message: read it (no text), keep it, or (empty) drop it."""
        if not draft_file:
            return ""
        try:
            if text is None:
                with open(draft_file, encoding="utf-8") as f:
                    return f.read()
            if text.strip():
                fd = os.open(draft_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
            elif os.path.exists(draft_file):
                os.remove(draft_file)
        except OSError:
            pass
        return ""

    width = lambda: max(20, term.size()[0] - 1)
    shown = list(recent)                                 # what this chat has shown, for the scrollback view
    screen = Screen(term, prompt=ACCENT + "❯" + OFF + " ")
    editor = Editor(hist, draft())
    screen.editor = editor
    status_text = (lambda: status() or f"{name} is waiting for you") if status else (lambda: None)
    done, paging = threading.Event(), threading.Event()
    resized = threading.Event()
    keys = Keys(term)
    term.start()
    try:
        rows_of = lambda lines: "".join(r + "\x1b[0m\r\n" for ln in lines for part in ln.split("\n") for r in wrap_words(part, width()))
        term.write(rows_of(paint.feed(list(recent), width())))
        if intro:                                        # where you joined: between what came before and the chat
            term.stop()
            try:
                intro()
            except Exception:
                pass
            finally:
                term.start()
        term.write(rows_of([DIM + HELP.format(name=name, f1=" · F1 help" if "/help" in local else "") + OFF]))
        try:
            screen.status = status_text()
            screen.busy = bool(status and status())
            screen.info = info() if info else None
        except Exception:
            screen.status = None
        screen.draw()

        def printer():
            held, last_status, since, info_at = [], screen.status, 0.0, 0.0
            while not done.is_set():
                try:
                    new = poll()
                    shown.extend(new)
                    held += new
                    if held and not paging.is_set():     # while the scrollback view is open, output waits
                        screen.above(paint.feed(held, width()))
                        held = []
                    changed = False
                    if status and time.monotonic() - since > 0.5:
                        since = time.monotonic()
                        busy = bool(status())
                        now = status_text()
                        if now != last_status or busy != screen.busy:
                            screen.busy, last_status, changed = busy, now, True
                    if info and time.monotonic() - info_at > 2:
                        info_at = time.monotonic()
                        fresh = info()
                        if fresh != screen.info:
                            screen.info, changed = fresh, True
                    if (changed or screen.busy) and not paging.is_set():   # (busy: the spinner turns)
                        with screen.lock:
                            screen.status = last_status
                            screen.draw()
                except Exception:                        # a hiccup reading the agent's output never ends the chat
                    pass
                done.wait(0.12 if screen.busy else interval)
        threading.Thread(target=printer, daemon=True).start()
        try:
            old = signal.signal(signal.SIGWINCH, lambda *_: resized.set())
        except (ValueError, AttributeError):             # not the main thread, or no such signal: no resize redraws
            old = None
        try:
            run(editor, screen, keys, term, completer, local, send, draft, paging, resized,
                lambda: backlog() if backlog else shown, width, earlier)
        finally:
            if old is not None:
                signal.signal(signal.SIGWINCH, old)
    finally:
        done.set()
        try:
            with screen.lock:
                screen.menu, screen.status = None, None
                screen.draw(finished=True)
        finally:
            term.stop()


def run(editor, screen, keys, term, completer, local, send, draft, paging, resized, transcript, width, earlier=None):
    """The chat's keyboard loop: each key edits the message, moves through the menu, or acts."""
    def refresh_menu(tab=False):
        typed = editor.text[:editor.cursor]
        items = completer.complete(typed, tab)
        if items and not (len(items) == 1 and typed.endswith(items[0][0]) and not tab):
            screen.menu = Menu(items, editor, tab)
        else:
            screen.menu = None

    def print_above(text):
        if text:
            screen.above(str(text).split("\n"))

    pastes = {}                                      # a long paste is a token in the box ([pasted 30 lines]) until sent
    def unfold(text):
        for token, pasted in pastes.items():
            text = text.replace(token, pasted)
        return text

    while True:
        try:
            key = keys.next(0.5)
        except EOFError:                                 # the input closed (a dropped connection): the draft is kept
            return
        if resized.is_set():
            resized.clear()
            screen.draw()
        if key is None:
            continue
        kind, what = key
        with screen.lock:
            menu = screen.menu
            if kind == "paste" and what.count("\n") + 1 >= FOLD:
                n = what.rstrip("\n").count("\n") + 1
                token = f"[pasted {n} lines" + (f" #{len(pastes) + 1}]" if pastes else "]")
                pastes[token] = what
                editor.insert(token)
                refresh_menu()
            elif kind in ("text", "paste"):
                editor.insert(what)
                refresh_menu()
            elif what == "enter":
                shown_text = editor.text
                text = unfold(shown_text)
                pastes.clear()
                screen.menu = None
                editor.set("")
                screen.above(([divider(width())] if text.strip() else []) +
                             [(screen.prompt if i == 0 else screen.more) + ln for i, ln in enumerate(shown_text.split("\n"))])
                editor.history.add(text)
                editor.at, editor.saved = len(editor.history.entries), ""
                draft("")
                word, _, rest = text.strip().partition(" ")
                if word.lower() in local:
                    try:
                        print_above(local[word.lower()](rest))
                    except Exception as e:
                        print_above(f"({word}: {e})")
                elif text.strip():
                    send(text)
                screen.draw()
                continue
            elif what in ("a-enter", "s-enter", "c-j", "a-c-j"):
                editor.insert("\n")
                screen.menu = None
            elif what == "tab":
                if menu and menu.items:
                    menu.apply(editor, menu.pick + 1)
                else:
                    items = completer.complete(editor.text[:editor.cursor], tab=True)
                    if len(items) == 1:
                        m = Menu(items, editor, True)
                        m.apply(editor, 0)
                        screen.menu = None
                    elif items:
                        screen.menu = Menu(items, editor, True)
                        prefix = os.path.commonprefix([t for t, _, _ in items])
                        typed = editor.text[screen.menu.start:editor.cursor]
                        if len(prefix) > len(typed):
                            editor.set(editor.text[:screen.menu.start] + prefix + editor.text[editor.cursor:],
                                       screen.menu.start + len(prefix))
                            screen.menu = Menu([(t, -len(prefix), d) for t, _, d in items], editor, True)
            elif what == "s-tab" and menu and menu.items:
                menu.apply(editor, menu.pick - 1)
            elif what in ("up", "down") and menu and menu.items:
                menu.apply(editor, menu.pick + (1 if what == "down" else -1))
            elif what == "escape":
                if menu:
                    if menu.pick >= 0:
                        editor.set(menu.text, menu.cursor)
                    screen.menu = None
            elif what in ("backspace", "c-h"):
                token = next((t for t in pastes if editor.text[:editor.cursor].endswith(t)), None)
                if token:                                # a folded paste goes as a whole
                    editor.kill(editor.cursor - len(token), editor.cursor)
                    del pastes[token]
                else:
                    editor.backspace()
                refresh_menu()
            elif what == "delete":
                editor.delete()
                refresh_menu()
            elif what == "c-d":
                if not editor.text:
                    return
                editor.delete()
            elif what == "c-c":                          # what you typed is dropped, the chat stays
                pastes.clear()
                editor.set("")
                editor.at = len(editor.history.entries)
                screen.menu = None
                draft("")
                screen.draw()
                continue
            elif what in ("left", "c-b"):
                editor.left()
                screen.menu = None
            elif what == "right":
                editor.right()
                screen.menu = None
            elif what in ("home", "c-a"):
                editor.home()
            elif what in ("end", "c-e"):
                editor.end()
            elif what in ("c-left", "a-left", "a-b"):
                editor.cursor = editor.word_left()
            elif what in ("c-right", "a-right", "a-f"):
                editor.cursor = editor.word_right()
            elif what in ("up", "c-p"):
                editor.up()
            elif what in ("down", "c-n"):
                editor.down()
            elif what == "c-u":
                editor.kill(editor.line_start(), editor.cursor)
            elif what == "c-k":
                editor.kill(editor.cursor, editor.line_end() if editor.cursor < editor.line_end() else editor.cursor + 1)
            elif what in ("c-w", "a-backspace"):
                editor.kill(editor.word_left(), editor.cursor)
            elif what == "a-d":
                editor.kill(editor.cursor, editor.word_right())
            elif what == "c-l":
                term.write("\x1b[H\x1b[2J")
                screen.shown = False
            elif what == "c-z" and isinstance(term, Terminal) and hasattr(signal, "SIGTSTP"):
                screen.hide()
                term.stop()
                os.kill(os.getpid(), signal.SIGTSTP)     # back here when it's brought to the foreground
                term.start()
            elif what in ("f1", "f2"):
                word = "/help" if what == "f1" else "/show"
                if word in local:
                    try:
                        print_above(local[word](""))
                    except Exception:
                        pass
                    continue
            elif what == "pageup":                       # the chat above scrolls back in place, then comes back
                paging.set()
                try:
                    try:
                        lines = transcript()
                    except Exception:
                        lines = []
                    scroll_inline(screen, term, keys, lines, earlier)
                except EOFError:
                    return
                finally:
                    paging.clear()
                continue
            elif what == "c-f":                          # the search view, then back where you were
                screen.hide()
                paging.set()
                try:
                    try:
                        lines = transcript()
                    except Exception:
                        lines = []
                    scrollback(lines, search=what == "c-f", width=width(), term=term, keys=keys, earlier=earlier)
                except EOFError:
                    return
                finally:
                    paging.clear()
            else:
                continue                                 # keys with no job here change nothing
            draft(unfold(editor.text))
            screen.draw()


def plain(name, recent, poll, send, local):
    """When there's no terminal to draw on (input from a pipe): lines in, output printed as it comes."""
    for line in recent:
        print(line)
    done = threading.Event()

    def printer():
        while not done.is_set():
            try:
                for line in poll():
                    print(line, flush=True)
            except Exception:
                pass
            done.wait(0.3)
    threading.Thread(target=printer, daemon=True).start()
    try:
        for line in sys.stdin:
            text = line.rstrip("\n")
            word, _, rest = text.strip().partition(" ")
            if word.lower() in local:
                answer = local[word.lower()](rest)
                if answer:
                    print(answer, flush=True)
            elif text.strip():
                send(text)
    finally:
        done.set()
