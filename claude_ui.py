"""
Reads and drives the Claude desktop app's window through Windows accessibility
(the same information screen readers use): which chat is open, the chats in the
sidebar, switching chats, and putting the cursor in the message box.

Every function returns None/False/[] instead of raising when Claude's layout
isn't what it expects, so a Claude update can't crash the voice app.
"""

import difflib
import re
import time

import uiautomation as auto

TITLE_SUFFIXES = (" - Claude Code", " - Claude")
NOT_CHATS = {"New", "Search", "Artifacts", "New from a template", "Scheduled", "Plugins",
             "Group and sort", "Customize", "Settings", "No folder"}
STATUS_WORDS = re.compile(r"\s+(Running|Needs input|Started by .*|Awaiting input.*|Done|Failed.*)$")


def _name(c):
    """A control's name, or '' if it vanished while reading (Claude redrew its sidebar)."""
    try:
        return c.Name or ""
    except Exception:
        return ""


def _window(hwnd):
    try:
        return auto.ControlFromHandle(hwnd) if hwnd else None
    except Exception:
        return None


def _find_all(root, pred, max_depth, depth=0, out=None):
    out = [] if out is None else out
    if root is None or depth > max_depth:
        return out
    try:
        if pred(root):
            out.append(root)
        for child in root.GetChildren():
            _find_all(child, pred, max_depth, depth + 1, out)
    except Exception:
        pass
    return out


def _find_first(root, pred, max_depth, depth=0):
    if root is None or depth > max_depth:
        return None
    try:
        if pred(root):
            return root
        for child in root.GetChildren():
            hit = _find_first(child, pred, max_depth, depth + 1)
            if hit is not None:
                return hit
    except Exception:
        pass
    return None


def current_chat(hwnd):
    """The title of the chat open in Claude's main view, e.g. 'Website redesign'."""
    win = _window(hwnd)
    doc = _find_first(win, lambda c: c.ControlTypeName == "DocumentControl"
                      and c.AutomationId == "RootWebArea"
                      and (c.Name or "").endswith(TITLE_SUFFIXES), max_depth=12)
    if doc is None:
        return None
    name = _name(doc)
    if not name:
        return None
    for suffix in TITLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)].strip()
    return name


def list_chats(hwnd):
    """[(title, button)] for every chat visible in Claude's sidebar."""
    win = _window(hwnd)
    sidebars = _find_all(win, lambda c: c.ControlTypeName == "GroupControl" and c.Name == "Sidebar",
                         max_depth=20)
    buttons = []
    for sb in sidebars:
        buttons += _find_all(sb, lambda c: c.ControlTypeName == "ButtonControl", max_depth=14)
    names = [_name(b) for b in buttons]
    folders = {n[len("New session in "):] for n in names if n.startswith("New session in ")}
    chats, seen = [], set()
    for b, name in zip(buttons, names):
        if (not name or name in NOT_CHATS or name.startswith(("More options", "New session in",
                                                               "Hide nested", "Show nested"))):
            continue
        # The exact title is the button's text; the button's own name may add a status.
        text = _find_first(b, lambda c: c.ControlTypeName == "TextControl" and c.Name, max_depth=4)
        title = (_name(text) if text is not None else STATUS_WORDS.sub("", name)).strip()
        if not title or title in folders or title in NOT_CHATS or title in seen:
            continue
        seen.add(title)
        chats.append((title, b))
    return chats


def list_projects(hwnd):
    """{folder name: {"header": button, "new": button, "chats": [titles, newest first]}} from the sidebar."""
    win = _window(hwnd)
    sidebars = _find_all(win, lambda c: c.ControlTypeName == "GroupControl" and c.Name == "Sidebar",
                         max_depth=20)
    buttons = []
    for sb in sidebars:
        buttons += _find_all(sb, lambda c: c.ControlTypeName == "ButtonControl", max_depth=14)
    chat_titles = {t for t, _ in list_chats(hwnd)}
    projects, current, previous = {}, None, None
    for b in buttons:
        name = _name(b)
        if name.startswith("New session in "):
            current = name[len("New session in "):]
            header = previous if previous is not None and _name(previous) == current else None
            projects.setdefault(current, {"header": header, "new": b, "chats": []})
        elif current and name and not name.startswith(("More options", "Hide nested", "Show nested")):
            text = _find_first(b, lambda c: c.ControlTypeName == "TextControl" and c.Name, max_depth=4)
            title = (_name(text) if text is not None else STATUS_WORDS.sub("", name)).strip()
            if title in chat_titles and title not in projects[current]["chats"]:
                projects[current]["chats"].append(title)
        if name and name not in ("Group and sort",) and not name.startswith("New session in "):
            previous = b
    # A folder's header comes right before its "Group and sort" button; find it by name if missed.
    for folder, info in projects.items():
        if info["header"] is None:
            info["header"] = next((b for b in buttons if _name(b) == folder), None)
    return projects


def _words(text):
    return re.sub(r"[^a-z0-9 ]", " ", text.lower()).split()


def match_chat(spoken, chats):
    """The chat whose title best matches what was said, or None if nothing is close enough."""
    best, score = match_with_score(spoken, chats)
    return best


def _score(said, title):
    t = " ".join(_words(title))
    ratio = difflib.SequenceMatcher(None, said, t).ratio()
    said_words, title_words = said.split(), set(t.split())
    # How much of what was said appears in the title (allows saying just part of a long title).
    overlap = sum(1 for w in set(said_words)
                  if any(difflib.SequenceMatcher(None, w, tw).ratio() > 0.8 for tw in title_words))
    coverage = overlap / max(len(set(said_words)), 1)
    return max(ratio, coverage * 0.95 if overlap >= min(2, len(set(said_words))) else 0)


def match_with_score(spoken, chats):
    words = _words(spoken)
    if not words:
        return None, 0.0
    # Also try the name without trailing words the speech model tacked on
    # ("budget tracker check it out" -> "budget tracker"); a shorter guess costs a little.
    guesses = [(" ".join(words[:k]), 1.0 - 0.04 * (len(words) - k))
               for k in range(len(words), min(2, len(words)) - 1, -1)]
    best, best_score, second = None, 0.0, 0.0
    for title, button in chats:
        score = max(_score(g, title) * weight for g, weight in guesses)
        if score > best_score:
            best, best_score, second = (title, button), score, best_score
        elif score > second:
            second = score
    # A clear match, or a weaker one that is well ahead of every other chat.
    if best_score >= 0.6 or (best_score >= 0.5 and best_score - second >= 0.12):
        return best, best_score
    return None, best_score


def switch_to(button):
    try:
        button.GetInvokePattern().Invoke()
        return True
    except Exception:
        try:
            button.Click(simulateMove=False)
            return True
        except Exception:
            return False


def wait_for_chat(hwnd, title, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if current_chat(hwnd) == title:
            return True
        time.sleep(0.15)
    return False


def _prompt_box(win):
    return _find_first(win, lambda c: c.ControlTypeName == "EditControl" and c.Name == "Prompt",
                       max_depth=45)


def focus_prompt(hwnd):
    """Put the cursor in Claude's message box."""
    box = _prompt_box(_window(hwnd))
    if box is None:
        return False
    try:
        box.SetFocus()
        return True
    except Exception:
        return False


# ---- reading replies aloud, with the Claude app's own "Read aloud" button

def _chat_area(win):
    """The list of messages in the open chat (falls back to the whole window)."""
    area = _find_first(win, lambda c: c.ControlTypeName == "GroupControl" and c.Name == "Chat messages",
                       max_depth=40)
    return area if area is not None else win


def _buttons_named(root, names, max_depth=30):
    return _find_all(root, lambda c: c.ControlTypeName == "ButtonControl" and _name(c) in names, max_depth)


def _stop_button(win):
    """The Stop button next to the message box, shown while Claude is working (else None)."""
    node = _prompt_box(win)
    for _ in range(5):  # the Stop/Send button sits a few levels up from the message box
        try:
            node = node.GetParentControl() if node is not None else None
        except Exception:
            node = None
        if node is None:
            break
        found = _buttons_named(node, {"Stop"}, max_depth=6)
        if found:
            return found[0]
    return None


def claude_busy(hwnd):
    """True while Claude is still writing a reply (the Stop button shows next to the message box)."""
    win = _window(hwnd)
    if win is None:
        return False
    area = _chat_area(win)
    if _find_first(area, lambda c: c.ControlTypeName == "GroupControl"
                   and _name(c) == "Currently streaming message", max_depth=4) is not None:
        return True
    return _stop_button(win) is not None


def stop_claude(hwnd):
    """Presses Stop while Claude is working. False if Claude wasn't working."""
    button = _stop_button(_window(hwnd))
    return button is not None and switch_to(button)


def new_chat(hwnd):
    """Presses New in Claude's sidebar to start a fresh chat."""
    win = _window(hwnd)
    sidebars = _find_all(win, lambda c: c.ControlTypeName == "GroupControl" and c.Name == "Sidebar",
                         max_depth=20)
    for sb in sidebars:
        found = _buttons_named(sb, {"New"}, max_depth=14)
        if found:
            return switch_to(found[0])
    return False


def scroll_chat(hwnd, where):
    """Scrolls the open chat: where is "up", "down", "top" or "bottom"."""
    area = _chat_area(_window(hwnd))
    node = area
    for _ in range(12):  # the scrolling box is a few levels above the messages
        try:
            node = node.GetParentControl() if node is not None else None
            sp = node.GetPattern(auto.PatternId.ScrollPattern) if node is not None else None
        except Exception:
            sp = None
        if node is None:
            return False
        try:
            if sp is None or not sp.VerticallyScrollable:
                continue
            if where == "top":
                sp.SetScrollPercent(auto.ScrollPattern.NoScrollValue, 0)
            elif where == "bottom":
                sp.SetScrollPercent(auto.ScrollPattern.NoScrollValue, 100)
            else:
                amount = auto.ScrollAmount.LargeDecrement if where == "up" else auto.ScrollAmount.LargeIncrement
                sp.Scroll(auto.ScrollAmount.NoAmount, amount)
            return True
        except Exception:
            return False
    return False


def is_reading(hwnd):
    """True while Claude is reading a reply out loud (its button shows Pause)."""
    return bool(_buttons_named(_chat_area(_window(hwnd)), {"Pause"}))


def read_last_reply(hwnd):
    """Presses Read aloud on Claude's newest reply. False if there's no reply to read."""
    buttons = _buttons_named(_chat_area(_window(hwnd)), {"Read aloud"})
    return bool(buttons) and switch_to(buttons[-1])


def stop_reading(hwnd):
    """Stops Claude reading out loud. True if it was reading."""
    buttons = _buttons_named(_chat_area(_window(hwnd)), {"Pause"})
    for b in buttons:
        switch_to(b)
    return bool(buttons)
