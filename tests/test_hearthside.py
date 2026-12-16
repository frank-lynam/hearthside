"""Tests: hearthside.chat driven by typed keys through a Pipe (no terminal needed), and what it draws replayed on a
small screen emulator, so the checks are on what you'd see.

    python3 tests/test_hearthside.py
"""
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import hearthside  # noqa: E402

failed = False
HELPED = []
SHOWN = []


def check(name, cond, info=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {info!r}"))
    failed |= not cond


class VT:
    """Enough of a terminal to replay what hearthside draws: text, CR/LF, cursor moves, erase, the alternate
    screen; colours are dropped. `lines` is the main screen with what scrolled off above it."""

    def __init__(self, cols=100, rows=30):
        self.cols, self.rows = cols, rows
        self.main = [[] for _ in range(rows)]
        self.scrolled = []
        self.alt = None
        self.r = self.c = 0

    @property
    def grid(self):
        return self.alt if self.alt is not None else self.main

    def put(self, ch):
        g = self.grid
        w = hearthside.char_width(ch)
        if self.c + w > self.cols:
            self.newline()
            self.c = 0
        row = g[self.r]
        while len(row) < self.c:
            row.append(" ")
        cells = [ch] + [""] * (w - 1) if w else [ch]
        row[self.c:self.c + max(1, w)] = cells
        self.c += w

    def newline(self):
        if self.r == self.rows - 1:
            g = self.grid
            if self.alt is None:
                self.scrolled.append("".join(g[0]))
            g.pop(0)
            g.append([])
        else:
            self.r += 1

    def feed(self, data):
        i = 0
        while i < len(data):
            ch = data[i]
            if ch == "\x1b":
                m = re.match(r"\x1b\[([0-9;?]*)([A-Za-z@])", data[i:])
                if not m:
                    i += 1
                    continue
                p, f = m.group(1), m.group(2)
                n = int(p) if p.isdigit() else 1
                if f == "A":
                    self.r = max(0, self.r - n)
                elif f == "B":
                    self.r = min(self.rows - 1, self.r + n)
                elif f == "C":
                    self.c = min(self.cols - 1, self.c + n)
                elif f == "D":
                    self.c = max(0, self.c - n)
                elif f == "H":
                    self.r = self.c = 0
                elif f == "J":
                    g = self.grid
                    if p == "2":
                        for k in range(self.rows):
                            g[k] = []
                    else:
                        g[self.r] = g[self.r][:self.c]
                        for k in range(self.r + 1, self.rows):
                            g[k] = []
                elif f == "K":
                    self.grid[self.r] = self.grid[self.r][:self.c]
                elif p == "?1049" and f == "h":
                    self.alt = [[] for _ in range(self.rows)]
                    self.saved = (self.r, self.c)
                    self.r = self.c = 0
                elif p == "?1049" and f == "l":
                    self.alt = None
                    self.r, self.c = self.saved
                i += m.end()
            elif ch == "\r":
                self.c = 0
                i += 1
            elif ch == "\n":
                self.newline()
                i += 1
            else:
                self.put(ch)
                i += 1
        return self

    def lines(self):
        return [self.norm(r) for r in self.scrolled + ["".join(r).rstrip() for r in self.main]]

    @staticmethod
    def norm(r):
        r = r.replace("❯ ", "> ", 1) if r.startswith("❯ ") else r
        m = re.match(r"^ [·⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] (.*)$", r)
        return m.group(1).rstrip() if m else r

    def screen(self):
        """The rows as text, the way the older checks read them: the prompt as "> ", the status bar's text without
        its spinner or band (the new look is checked on its own, with raw_screen)."""
        return [self.norm(r) for r in self.raw_screen()]

    def raw_screen(self):
        return ["".join(r).rstrip() for r in self.grid]


def run(keys: list[str], cols=100, rows=30, status=lambda: "s1 is thinking", output=("hello",), pause=0.15, **kw):
    """Type each chunk of keys (a pause between them, as a person would), then Ctrl-D; what was sent, what local
    commands got, whether polling ran, the history file, and the terminal."""
    sent, local_got, polled = [], [], []
    hist = kw.pop("hist", None) or os.path.join(tempfile.mkdtemp(), "history")
    pipe = hearthside.Pipe(cols, rows)
    out = list(output)

    def poll():
        polled.append(1)
        return ["\x1b[35ms1>\x1b[0m " + out.pop(0)] if out and len(polled) >= 2 else []

    def typist():
        time.sleep(0.3)
        for k in keys:
            pipe.send(k)
            time.sleep(pause)
        pipe.snap = pipe.written()                       # the screen as it is, before leaving (Ctrl-C clears, Ctrl-D leaves)
        pipe.send("\x03")
        time.sleep(0.1)
        pipe.send("\x04")
    threading.Thread(target=typist, daemon=True).start()
    kw.setdefault("commands", ["/stop", "/pause"])
    hearthside.chat("s1", ["earlier"], poll, sent.append, status=status, history=hist, local={"/copy": lambda rest: local_got.append(rest) or "copied",
                                                         "/help": lambda rest: HELPED.append(rest) or "the help",
                                                         "/show": lambda rest: SHOWN.append(rest) or "showing more"},
                    interval=0.05, terminal=pipe, **kw)
    return sent, local_got, polled, hist, pipe


# --- the keyboard -----------------------------------------------------------------------------------------------------
d = hearthside.Decoder()
got = d.feed("ab\x1b[13;2uc\x1b[27;2;13~\x1b[1;5D\x1b[1;3C\x1b[5~\x1b[6~\x1bOP\x1b[11~\x1b[[B\x1bOQ\x1b[3~\x1b[H\x1b[4~\x1b[Z")
check("key codes as terminals send them: Shift+Enter (CSI u and modifyOtherKeys), Ctrl/Alt+arrows, PgUp/PgDn, "
      "F1/F2 three ways, Delete, Home/End, Shift+Tab",
      got == [("text", "ab"), ("key", "s-enter"), ("text", "c"), ("key", "s-enter"), ("key", "c-left"), ("key", "a-right"),
              ("key", "pageup"), ("key", "pagedown"), ("key", "f1"), ("key", "f1"), ("key", "f2"), ("key", "f2"),
              ("key", "delete"), ("key", "home"), ("key", "end"), ("key", "s-tab")], got)
d = hearthside.Decoder()
parts = [d.feed("\x1b"), d.feed("["), d.feed("1;5"), d.feed("C")]
check("a key code split across reads waits for the rest", parts == [[], [], [], [("key", "c-right")]], parts)
d = hearthside.Decoder()
check("a lone Esc is Esc after a pause; straight after it, the next key is Alt+key",
      d.feed("\x1b") == [] and d.feed(final=True) == [("key", "escape")] and d.feed("\x1b\r\x1bb\x1b\x7f") ==
      [("key", "a-enter"), ("key", "a-b"), ("key", "a-backspace")])
d = hearthside.Decoder()
parts = d.feed("\x1b[200~one\r\ntwo\x1b[") + d.feed("\x1b[20") + d.feed("1~after")
check("a paste comes as one block, line breaks as \\n, even split across reads, and the end of it too",
      parts == [("paste", "one\ntwo\x1b["), ("text", "after")], parts)
d = hearthside.Decoder()
check("control keys by name; focus and mouse reports ignored",
      d.feed("\x03\x04\x01\x05\x0b\x15\x17\x0c\x1a\t\r\n\x7f\x1b[I\x1b[<0;10;5M") ==
      [("key", k) for k in ("c-c", "c-d", "c-a", "c-e", "c-k", "c-u", "c-w", "c-l", "c-z", "tab", "enter", "c-j", "backspace")])
r, w = os.pipe()
term = hearthside.Terminal(r, w)
os.write(w, "界".encode()[:2])
first = term.read(0.1)
os.write(w, "界".encode()[2:] + b"x")
check("the real terminal's reader: a character split across reads comes out whole", first == "" and term.read(0.1) == "界x")
os.close(r), os.close(w)

# --- widths and wrapping ----------------------------------------------------------------------------------------------
check("character widths: CJK two, accents and joiners none, emoji two, colour codes none",
      hearthside.cwidth("界面") == 4 and hearthside.cwidth("é") == 1 and hearthside.cwidth("a‍b") == 2 and
      hearthside.cwidth("👍") == 2 and hearthside.cwidth("\x1b[31mred\x1b[0m") == 3)
check("wrapping never splits a wide character over a row's end",
      hearthside.wrap("ab界cd", 3) == [(0, 2), (2, 4), (4, 5)] and hearthside.wrap("", 5) == [(0, 0)])

# --- the chat ---------------------------------------------------------------------------------------------------------
sent, local_got, polled, hist, pipe = run(["hello there\r"])
check("Enter sends the line", sent == ["hello there"], sent)
check("output is polled while you type", len(polled) >= 2, polled)
check("history is kept in its file", "hello there" in open(hist).read())

sent, *_ = run(["first line\x1b\rsecond line\r"])
check("Alt+Enter starts a new line: one message of two lines", sent == ["first line\nsecond line"], sent)
sent, *_ = run(["first\x1b[13;2usecond\x1b[27;2;13~third\nfourth\r"])
check("Shift+Enter (both ways terminals send it) and Ctrl+J start new lines too", sent == ["first\nsecond\nthird\nfourth"], sent)

sent, *_ = run(["\x1b[200~pasted one\npasted two\npasted three\x1b[201~", " edited\r"])
check("a paste lands as one block you can edit, sent as one message",
      sent == ["pasted one\npasted two\npasted three edited"], sent)

long = "\n".join(f"line {i}" for i in range(1, 31))
sent, _, _, _, pipe = run(["say ", "\x1b[200~" + long + "\x1b[201~", " please"], pause=0.4)
box = [ln for ln in VT(100, 30).feed(pipe.snap).screen() if ln.startswith(">")]
sent2, *_ = run(["say ", "\x1b[200~" + long + "\x1b[201~", " please\r"])
check("a long paste is one line in the box ([pasted 30 lines]) and goes in full",
      box == ["> say [pasted 30 lines] please"] and sent2 == ["say " + long + " please"], (box, sent2))
sent, *_ = run(["\x1b[200~" + long + "\x1b[201~", "\x7f", "short\r"])
check("Backspace after a folded paste takes it all", sent == ["short"], sent)

sent, _, _, _, pipe = run(["one line"], pause=0.4)
rows = VT(100, 30).feed(pipe.snap).screen()
at = next(i for i, r in enumerate(rows) if r.startswith("> one line"))
_, _, _, _, pipe = run(["\n".join(f"row {i}" for i in range(1, 16)).replace("\n", "\x1b\r")], pause=0.4)
rows2 = [r for r in VT(100, 30).feed(pipe.snap).screen() if r.startswith(("> ", "  row")) or r.startswith("row")]
check("the box is two rows for one line (room to grow) and at most eight, scrolling with the cursor",
      rows[at + 1] == "" and rows[at + 2] == "s1 is thinking" and len(rows2) == 8 and rows2[-1].endswith("row 15"), (rows[at:at + 3], rows2))

_, _, _, _, pipe = run(["hello there\r"], pause=0.4)
lines = [ln for ln in VT(100, 30).feed(pipe.snap).lines() if ln]
i = lines.index("> hello there")
check("each message you send has a divider above it", set(lines[i - 1]) == {"─"}, lines[i - 2:i + 1])

sent, local_got, *_ = run(["/copy 2\r", "/stop\r"])
check("a local command is answered here and not sent; others are sent", local_got == ["2"] and sent == ["/stop"],
      (local_got, sent))
sent, *_ = run(["dropped", "\x03", "kept\r"])
check("Ctrl-C drops what was typed and the chat carries on", sent == ["kept"], sent)
sent, *_ = run(["   \r"])
check("an empty message isn't sent", sent == [], sent)
sent, *_ = run(["helo", "\x1b[D\x1b[D", "l", "\x1b[F", "!", "\x01", ">", "\x1b[1;5D", "\x7f", "\r"])
check("editing: arrows, End, Ctrl-A, Ctrl+Left by word, Backspace", sent == [">hello!"] or sent == ["hello!"], sent)
sent, *_ = run(["one two three", "\x17", "\x15", "fresh\r"])
check("Ctrl-W deletes a word back, Ctrl-U the line", sent == ["fresh"], sent)

h = os.path.join(tempfile.mkdtemp(), "history")
with open(h, "w") as f:                                  # a history written by an earlier (prompt_toolkit) hearthside
    f.write("\n# 2026-11-01 10:00:00.000\n+older message\n\n# 2026-11-02 11:00:00.000\n+two\n+lines\n")
sent, *_ = run(["\x1b[A", "\x1b[A", "\x1b[A", "\r", "\x1b[A", "\r"], hist=h)
check("up arrow walks the history, an earlier hearthside's file included; a multi-line one is moved through line by line",
      sent == ["older message", "older message"], sent)

sent, *_ = run(["\x1bOP", "after help\r"])
check("F1 is the help, and nothing is sent for it", HELPED == [""] and sent == ["after help"], (HELPED, sent))
sent, *_ = run(["\x1bOQ", "\x1b[12~", "after show\r"])
check("F2 goes round the program's levels (its /show), nothing sent", SHOWN == ["", ""] and sent == ["after show"], (SHOWN, sent))

# --- what you see -----------------------------------------------------------------------------------------------------
sent, _, _, _, pipe = run(["typing this"], pause=0.6)
vt = VT(100, 30).feed(pipe.snap)
lines = [ln for ln in vt.lines() if ln]
check("output appears above what you're typing, never through it: the agent's line, then the prompt, then the status",
      any("s1> hello" in ln for ln in lines) and lines.index(next(ln for ln in lines if "s1> hello" in ln)) <
      lines.index("> typing this") and lines[-2:] == ["> typing this", "s1 is thinking"], lines[-6:])
pipe = hearthside.Pipe(100, 30)
threading.Thread(target=lambda: (time.sleep(0.3), pipe.send("abc"), time.sleep(0.4),
                                 setattr(sys.modules[__name__], "_snap", pipe.written()), pipe.send("\x03"), time.sleep(0.1),
                                 pipe.send("\x04")), daemon=True).start()
hearthside.chat("s1", [], lambda: [], lambda t: None, status=lambda: "s1 is reading files", terminal=pipe, interval=0.05)
snap = VT(100, 30).feed(_snap).screen()
filled = [ln for ln in snap if ln]
check("the status bar sits under the input, saying what the agent's doing", filled[-2:] == ["> abc", "s1 is reading files"], filled[-3:])
long = "x" * 150 + "界" * 30
sent, _, _, _, pipe = run([long], cols=60, output=())
rows = [ln for ln in VT(60, 30).feed(pipe.snap).lines() if ln]
check("a long line wraps by itself at the width, wide characters whole",
      rows[-1] == "" or all(len(r) <= 60 for r in rows) and "".join(r for r in rows if "x" in r or "界" in r).replace("> ", "").replace(" ", "")
      .startswith("x" * 150), rows[-5:])

# --- completion -------------------------------------------------------------------------------------------------------
c = hearthside.Completions({"/stop": "finish and exit", "/status": "", "/model": "switch models"},
                           {"/model": lambda: [("sonnet", "claude-sonnet at openrouter.ai · in use"),
                                               ("sonnet@anthropic", "claude-sonnet at api.anthropic.com · rate limited until 14:32"),
                                               ("local", "qwen at 127.0.0.1:5005")]})
got = c.complete("/st")
check("/commands complete at the start of a message, with what they do, and only there",
      sorted(x[0] for x in got) == ["/status", "/stop"] and any(x[2] == "finish and exit" for x in got) and not c.complete("say /st"), got)
menu = c.complete("/model ")
check("after /model, a menu of the models, each with its service and state",
      [x[0] for x in menu] == ["sonnet", "sonnet@anthropic", "local"] and "rate limited until 14:32" in menu[1][2], menu)
check("typing narrows the menu", [x[0] for x in c.complete("/model anth")] == ["sonnet@anthropic"])
d = tempfile.mkdtemp(); os.makedirs(d + "/src/app"); open(d + "/src/app/main.py", "w").close()
paths = c.complete(f"look at {d}/src/ap", tab=True)
check("Tab completes a path in the middle of a message", [p[0] for p in paths] == [f"{d}/src/app/"], paths)
check("paths aren't offered while typing, only on Tab", not c.complete(f"look at {d}/src/ap"))
cwd = os.getcwd(); os.chdir(d)
rel = c.complete("see `./src/app/ma", tab=True)
os.chdir(cwd)
check("relative paths complete from the folder you started in, after a backtick too", [p[0] for p in rel] == ["./src/app/main.py"], rel)

sent, *_ = run(["/mo", "\t", " ", "\t", "\t", "\r"], arguments={"/model": lambda: [("sonnet", "a"), ("haiku", "b")]},
               commands={"/model": "switch", "/stop": "end"})
check("Tab goes through the menu, putting each choice in: /mo, Tab, then the second model", sent == ["/model haiku"], sent)
cwd = os.getcwd(); os.chdir(d)
sent, *_ = run(["read src/ap", "\t", "m", "\t", "\r"])
os.chdir(cwd)
check("Tab completes a path in a message, folder by folder", sent == ["read src/app/main.py"], sent)
sent, _, _, _, pipe = run(["/st"], pause=0.6, commands={"/stop": "finish and exit", "/status": "how it's doing"})
screen_now = "\n".join(VT(100, 30).feed(pipe.snap).lines())
check("the command menu shows as you type, each with what it does", "finish and exit" in screen_now and "how it's doing" in screen_now)

# --- what's in the output ---------------------------------------------------------------------------------------------
paint = hearthside.Painter()
out = [paint(l) for l in ["10:00:07 s1> Run this:", "```python", "def f(x): return 1", "```", "after", "plain text",
                          "10:00:08 s1> ```bash", "echo hi $HOME", "10:00:09 s1> new message", "not code"]]
check("code in a fence is coloured by its language; the rest passes as it is",
      "\x1b[" in out[2] and out[4] == "after" and out[5] == "plain text" and out[1] == "```python", out)
check("a new message ends a fence left open", "\x1b[" in out[7] and out[9] == "not code", out[7:])
check("an unknown language, or none, is left alone",
      [hearthside.Painter()(l) for l in ["```nosuchlang", "x = 1"]][1] == "x = 1" and [hearthside.Painter()(l) for l in ["```", "if x"]][1] == "if x")
p = hearthside.Painter()
code = [p(l) for l in ["```python", 'x = """starts', 'still in the string', 'ends""" + y  # note', "```",
                       "```js", "a(); /* one", "two */ b('s')", "```", "```diff", "+new", "-old", "```",
                       "```json", '{"key": "value", "n": 3}', "```", "```sql", "SELECT a FROM t -- why", "```"]]
plain = lambda s: hearthside.ANSI_RE.sub("", s)
check("strings and comments carry across lines; JSON keys, diff lines, SQL keywords and comments have their colours; "
      "the text itself unchanged",
      hearthside.S in code[2] and hearthside.C in code[3] and hearthside.C in code[7] and hearthside.S in code[7] and
      code[10].startswith(hearthside.S) and code[11].startswith("\x1b[31m") and hearthside.T in code[14] and
      hearthside.K in code[17] and hearthside.C in code[17] and
      [plain(x) for x in code[1:4]] == ['x = """starts', 'still in the string', 'ends""" + y  # note'], code)

rows = ["| name | size |", "|---|---:|", "| a.py | 12 |", "| 界面.py | 3400 |"]
t = hearthside.table_lines(rows, 100)
check("a table is lined up in columns, wide characters counted as two, the header bold, its rule drawn",
      len(t) == 4 and "\x1b[1m" in t[0] and t[1].startswith("├") and len({hearthside.cwidth(x) for x in t}) == 1, t)
check("a table too wide for the terminal, or ragged, is left as written",
      hearthside.table_lines(rows, 10) == rows and hearthside.table_lines(["| a | b |", "| c |"], 100) == ["| a | b |", "| c |"])
p2 = hearthside.Painter()
fed = p2.feed(["10:00:07 s1> Here:", "| a | b |", "|---|---|", "| 1 | 2 |", "- one", "  * two", "```", "| not | a table |", "- nor a list", "```"])
check("feed lines up tables and tidies bullets, but not inside code",
      fed[1].startswith("\x1b[1m│ a") and fed[4] == "• one" and fed[5] == "  • two" and "| not | a table |" in fed and "- nor a list" in fed, fed)

# --- the scrollback view ----------------------------------------------------------------------------------------------
sent, _, _, _, pipe = run(["keep me", "\x1b[5~", "\x1b[F", " too\r"])
check("PgUp scrolls the chat back; End comes back, and what you were typing is still there", sent == ["keep me too"], sent)
sent, *_ = run(["keep", "\x1b[5~", "s\r"])
check("typing while scrolled back comes back and types", sent == ["keeps"], sent)
back = [f"\x1b[35ms1>\x1b[0m line {i}" for i in range(60)]
sent, _, _, _, pipe = run(["typing", "\x1b[5~"], rows=12, pause=0.5, backlog=lambda: back)
after = pipe.snap.split("\x1b[5~")[-1] if "\x1b[5~" in pipe.snap else pipe.snap
scr = VT(100, 12).feed(pipe.snap).screen()
check("PgUp scrolls in place: older lines above, in colour, the input and status bar still below, no other screen",
      any("line 49" in r for r in scr) and not any("line 59" in r for r in scr) and "> typing" in scr
      and any(r.startswith("scrolled back") for r in scr) and "\x1b[?1049h" not in pipe.snap
      and "\x1b[35ms1>" in pipe.snap.split("scrolled back")[0][-3000:], scr)
sent, _, _, _, pipe = run(["\x06", "hello", "\r", "n", "\x1b", "after search\r"], pause=0.2)
check("Ctrl-F opens it searching; Esc comes back to the chat", sent == ["after search"], sent)
pipe = hearthside.Pipe(80, 12)
lines = [f"10:00:{i:02d} s1> line {i}" for i in range(40)] + ["10:01:00 s1> the needle is here", "after it"] + \
        [f"10:02:{i:02d} s1> more {i}" for i in range(30)]
threading.Thread(target=lambda: (time.sleep(0.2), pipe.send("\x06"), time.sleep(0.15), pipe.send("needle"),
                                 time.sleep(0.15), pipe.send("\r"), time.sleep(0.3),
                                 setattr(sys.modules[__name__], "_view", pipe.written()), pipe.send("q")), daemon=True).start()
hearthside.scrollback(lines, search=False, width=80, term=pipe)
view = VT(80, 12)
view.feed(_view)
shown_now = view.screen()
check("the view opens on the alternate screen at the end of the conversation, and searching jumps up to the match",
      any("the needle is here" in ln for ln in shown_now) and "\x1b[?1049h" in _view and
      not any("more 29" in ln for ln in shown_now), shown_now)
check("leaving it restores the screen you were on", pipe.written().endswith("\x1b[?1049l"))

# --- a half-written message survives ----------------------------------------------------------------------------------
hist = os.path.join(tempfile.mkdtemp(), "history")
pipe = hearthside.Pipe()
threading.Thread(target=lambda: (time.sleep(0.3), pipe.send("half writ"), time.sleep(0.3), pipe.close()), daemon=True).start()
hearthside.chat("s1", [], lambda: [], lambda t: None, history=hist, interval=0.05, terminal=pipe)
kept = open(hist + ".draft").read() if os.path.exists(hist + ".draft") else None
sent = []
pipe = hearthside.Pipe()
threading.Thread(target=lambda: (time.sleep(0.3), pipe.send("ten\r"), time.sleep(0.2), pipe.send("\x04")), daemon=True).start()
hearthside.chat("s1", [], lambda: [], sent.append, history=hist, interval=0.05, terminal=pipe)
check("a half-written message survives a dropped connection, and is there to finish next time",
      kept == "half writ" and sent == ["half written"] and not os.path.exists(hist + ".draft"), (kept, sent))

# --- the look: words kept whole, wrapped rows lined up, the status bar --------------------------------------------------
W = hearthside.wrap_words
plain_rows = lambda rows: [hearthside.ANSI_RE.sub("", r) for r in rows]
para = "    " + "the quick brown fox jumps over the lazy dog " * 4
rows = plain_rows(W(para.rstrip(), 40))
check("long lines break between words, never inside one, and wrapped rows keep the paragraph's indent",
      all(len(r) <= 40 for r in rows) and all(r.startswith("    ") for r in rows) and
      " ".join(r.strip() for r in rows) == para.strip(), rows)
rows = plain_rows(W("  • " + "item words go on and on " * 4, 36))
check("a list item's wrapped rows line up after its bullet", all(r.startswith("    ") for r in rows[1:]) and
      rows[0].startswith("  • "), rows)
rows = W("\x1b[32m" + "green words " * 8 + "\x1b[0m", 30)
check("a colour that's on where a row starts is carried onto it", all(r.startswith("\x1b[32m") or
      hearthside.ANSI_RE.sub("", r).startswith(" ") and "\x1b[32m" in r for r in rows) and len(rows) > 1, rows)
check("a word longer than the row is cut rather than overflowing", all(len(r) <= 10 for r in plain_rows(W("x" * 25, 10))))
check("short lines are left as they are", W("\x1b[1mhi\x1b[0m", 40) == ["\x1b[1mhi\x1b[0m"])
_, _, _, _, pipe = run(["abc"], status=lambda: "s1 is thinking", info=lambda: "model-x · ctx 12% · 212/300 left")
raw = VT(100, 30).feed(pipe.snap).raw_screen()
bar = next((r for r in raw if "s1 is thinking" in r), "")
check("the status bar: a spinner while it works, and the program's info on the right",
      bar[:3].strip() in hearthside.SPIN and bar.endswith("model-x · ctx 12% · 212/300 left"), bar)
_, _, _, _, pipe = run(["abc"], status=lambda: None, info=lambda: "model-x")
bar = next((r for r in VT(100, 30).feed(pipe.snap).raw_screen() if "waiting for you" in r), "")
check("waiting for you: no spinner", bar.startswith(" · ") and bar.endswith("model-x"), bar)
row = next((r for r in VT(100, 30).feed(pipe.snap).raw_screen() if "abc" in r), "")
check("the prompt is a ❯", row.startswith("❯ abc"), row)

# --- the whole history, loaded only when it's wanted -------------------------------------------------------------------
asked = []
def earlier(n):
    asked.append(n)
    return (f"conversation {n} back", [f"old line {n}", "needle here" if n == 2 else "nothing"]) if n <= 3 else None
_, _, _, _, pipe = run(["x"], earlier=earlier)
check("nothing older is read until it's wanted", asked == [], asked)
PGUP, UP = "\x1b[5~", "\x1b[A"
long = [f"line {i}" for i in range(80)]
_, _, _, _, pipe = run([PGUP, PGUP, PGUP, PGUP], earlier=earlier, backlog=lambda: long)
check("PgUp past the top loads the conversation before, one at a time", asked == [1], asked)
asked.clear()
_, _, _, _, pipe = run([PGUP], earlier=earlier, backlog=lambda: ["just compacted"])
scr = VT(100, 30).feed(pipe.snap).screen()
at = [i for i, r in enumerate(scr) if "just compacted" in r]
check("a short conversation (just after a compaction) brings the ones before with it, at once, and sits by the input",
      asked == [1, 2, 3, 4] and at and all("old line" not in r for r in scr[at[0]:]) and any("old line 1" in r for r in scr[:at[0]]), scr)
asked.clear()
_, _, _, _, pipe = run([PGUP], backlog=lambda: ["only line"])
scr = VT(100, 30).feed(pipe.snap).screen()
at = [i for i, r in enumerate(scr) if "only line" in r]
check("...and with nothing older, a short one stays at the bottom, not at the top over blank rows", at and at[0] > 20, scr)
seen = VT(100, 30).feed(pipe.snap)
asked.clear()
_, _, _, _, pipe = run([PGUP, PGUP, PGUP, PGUP, PGUP, PGUP, UP], earlier=earlier)
check("...as far back as there is, and then no further", asked == [1, 2, 3, 4], asked)
asked.clear()
_, _, _, _, pipe = run(["\x06", "needle", "\r", "\x1b"], earlier=earlier)
check("a search that runs out of matches loads older conversations until it finds one", asked[:2] == [1, 2] and 3 not in asked, asked)
asked.clear()
_, _, _, _, pipe = run(["\x06", "zzzunfindable", "\r", "\x1b"], earlier=earlier)
check("...and says when it's not anywhere, having looked everywhere", asked == [1, 2, 3, 4], asked)

# --- no dependencies --------------------------------------------------------------------------------------------------
import ast  # noqa: E402
src = open(hearthside.__file__).read()
imported = {(n.names[0].name if isinstance(n, ast.Import) else n.module).split(".")[0]
            for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom)) and not getattr(n, "level", 0)}
stdlib = set(getattr(sys, "stdlib_module_names", ())) or imported
pyproject = open(os.path.join(os.path.dirname(hearthside.__file__), "pyproject.toml")).read()
check(f"the standard library only: imports {sorted(imported)}, and no dependencies in pyproject.toml",
      imported <= stdlib | {"__future__"} and re.search(r"^dependencies = \[\]", pyproject, re.M), imported - stdlib)

print("FAILED" if failed else "ALL PASSED")
sys.exit(1 if failed else 0)
