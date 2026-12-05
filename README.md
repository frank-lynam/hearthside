# hearthside

The chat terminal for [hobkin](https://github.com/frank-lynam/hobkin): the seat by the fire where you talk to it.

hobkin is one standard-library file, and its own `hobkin chat` is deliberately plain, for when nothing else can
be installed: lines in, output printed as it comes. Install hearthside beside it and `hobkin chat` uses it instead:

```bash
pip install hearthside        # or: pip install "hobkin[chat]"
hobkin chat
```

Like hobkin, it's the Python standard library and nothing else: **no dependencies**. It drives the terminal itself
(raw mode, the key codes terminals send, ANSI drawing), so it's for POSIX terminals: Linux, macOS, WSL.

- **Input that's yours.** Enter sends. Alt+Enter starts a new line (so does Shift+Enter, in terminals that tell
  it apart from Enter: kitty, WezTerm, recent iTerm2 and Windows Terminal; Ctrl+J works everywhere). A paste
  lands as one block you can edit before sending, however many lines it has; a long one (five lines or more)
  shows as one line, `[pasted 30 lines]`, and goes in full (Backspace takes it out whole). The box grows with
  what you write, from two rows to eight, then scrolls. Up arrow walks your history.
- **Output above, never through.** What the agent says appears above your prompt while you type, and each
  message you send has a divider above it.
- **A status bar** with what the agent's doing right now (a spinner while it works) and, on the right, the model,
  how full its context is and what's left of its rate limit (`nemotron-3-ultra · ctx 12% · 212/300 left`).
- **Words kept whole.** hearthside wraps every line itself, between words, never inside one, and a wrapped row lines up
  under its paragraph, list item or quote, so long replies read like prose rather than a ragged edge.
- **Messages you can tell apart:** each starts with its sender (`● lookout 13:56`) on a line of its own, with a
  little air above; your own have a rule above and the `❯` prompt.
- **Help on F1** (and `/help`): every command, a line each; `/help model` for one in full.
- **F2 goes round how much the chat shows:** hobkin's `talk` (what's said), `chores` (and its housekeeping),
  `tools` (and what it runs) and `full` (everything, output too); `/show LEVEL` picks one.
- **Commands complete as you type,** with what each does beside it. **`/model` then Tab is a model picker:** your
  configured models, each with its service, the one in use, and any rate limit it's waiting out. Pick the same model
  on another service when one runs out of quota, and the switch happens at once.
- **Code blocks in colour,** by the language their fence names: Python, shell, JavaScript/TypeScript, the C family
  (C, C++, Java, C#, Go, Rust, Swift, Kotlin...), SQL, Ruby/Lua/Perl, YAML/TOML/INI, CSS, JSON, HTML/XML and diffs.
- **Tab completes file paths** as you type them in a message, from the folder you started the chat in.
- **Scroll back:** PgUp scrolls the chat above the input back through the whole conversation, in place and in
  colour, with the input and status bar where they were (PgUp/PgDn and the arrows move; End, Esc, or PgDn at the
  bottom comes back; typing comes back and types).
- **The whole history, when you want it:** keep going up past the top and the conversation before comes in (hobkin
  hands over each one from before a compaction, under a `── ↑ set aside Thu 3 Dec 09:15` line), then the one before
  that, as far back as there is. Nothing older is read until you reach it.
- **Search everything:** Ctrl-F opens the conversation full-screen, searching (Enter to stop at a match, n and N for
  the next and the one before). When it runs out of matches it reaches back into older conversations, one at a time,
  until it finds one (`found 2 conversations back`) or says it isn't anywhere. Esc or q brings you back to the chat
  with what you were typing.
- **Where you joined:** the history comes first, then a marker, then the chat: hobkin draws its agent's antlers
  there, so what's new is never mixed up with what came before.
- **Tables lined up** in columns, and list bullets tidied, in the chat and in the scrollback.
- **Drafts kept:** a half-written message survives leaving the chat or a dropped connection, and is there to
  finish when you come back (beside the history file, as `HISTORY.draft`, until it's sent or cleared with Ctrl-C).
- **Not full-screen,** on purpose: your terminal's scrollback, search and copying work as they always do. To copy
  a code block the agent wrote, `/copy` (hobkin's) puts it on your clipboard; `/copy 2` the one before.

Ctrl-C clears what you've typed, Ctrl-D leaves. `HOBKIN_CHAT=plain hobkin chat` gives you hobkin's plain chat even
with hearthside installed.

## For other programs

hearthside never imports hobkin. Anything that can hand it a few callables can use it:

```python
import hearthside

hearthside.chat(
    "s1",                       # who you're talking to
    recent_lines,               # shown first (ANSI colour is fine)
    poll,                       # poll() -> new output lines; called from a thread
    send,                       # send(text): a message, newlines and all
    status=status,              # status() -> what it's doing, or None when it's waiting for you
    info=info,                  # info() -> a few words for the status bar's right side (model, context, limits)
    earlier=earlier,            # earlier(n) -> (label, lines) of the n-th conversation back, or None: PgUp and search reach it
    intro=intro,                # intro(): drawn between the history and the chat (where you joined)
    history="~/.my_history",    # input history (hearthside's own format)
    commands={"/stop": "finish and exit"},   # or just a list of words
    local={"/copy": copy, "/help": help},     # answered here, never sent: fn(rest) -> text to print ("/help" is F1)
    arguments={"/model": models},             # models() -> [(value, what it is)]: the menu after "/model "
    backlog=whole_conversation,               # backlog() -> lines, for PgUp (default: what this chat has shown)
)
```

`terminal=hearthside.Pipe()` runs it with no terminal at all: keys go in with `pipe.send()`, what it draws collects in
`pipe.out` (that's how the tests drive it).

## Development

`python3 tests/test_hearthside.py` drives `chat` with typed keys through a `Pipe` (no terminal needed) and replays what
it draws on a small screen emulator, so the checks are on what you'd see. Releases: publishing a GitHub
release `vX.Y.Z` matching `__version__` uploads to PyPI.
