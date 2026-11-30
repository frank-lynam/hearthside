# Working on hearthside

- **One module, `hearthside.py`, the standard library only: no dependencies, ever** (the owner's rule: a dependency needs
  a strong, specific argument, and a chat editor isn't one). It drives the terminal itself: raw mode (`termios`),
  the key codes terminals send (`Decoder`), ANSI drawing (`Screen`), the alternate screen for the scrollback view, its
  own code colouring. POSIX terminals only. It's hobkin's optional chat terminal; hobkin's own plain chat is the
  fallback and must keep working without it.
- **It never imports hobkin.** The contract is `chat(name, recent, poll, send, status=, history=, commands=,
  local=, arguments=, backlog=)`; hobkin calls it from `chat_terminal`, passing only the keywords this version's `chat` takes
  (so a newer hobkin works with an older hearthside). Change the contract only with hobkin in step, and keep it
  backwards compatible: an older hobkin may call a newer hearthside.
- **Never full-screen:** scrollback and copying out of the terminal are why it's inline.
- **Tests:** `python3 tests/test_hearthside.py` (a `Pipe` for the keys, a small screen emulator for what's drawn; no
  terminal). Add a check for every behaviour you change. A new key code: add it to the decoder's check. For drawing
  changes, also try it in a real terminal (tmux: `tmux new-session -d ... ; tmux send-keys ...; tmux capture-pane -p`).
- GitHub: `frank-lynam/hearthside` (remote `origin` uses the `github-hearthside` SSH alias). Commit and push
  finished work. PyPI `hearthside`: a GitHub release publishes it.
