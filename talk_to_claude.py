"""
Handsoff - hands-free voice input for the Claude desktop app.

Say "Hey Claude", talk, then finish with "enter". What you said is typed into
Claude's message box and sent, and the app goes back to waiting for "Hey Claude".

Rules:
  * It only works while the Claude app is open (in front, behind other windows
    or minimized). With Claude closed it ignores the microphone completely.
  * It only ever types into Claude: on "enter" it switches to the Claude window
    and sends there, never into Discord, a browser or anything else.
  * With "Hey Claude" turned off, it only listens while Claude is in front.
  * "enter" only sends when it is the LAST word you say before pausing.
    "enter the room" does not send. "...can you do this. Enter." does.

Voice commands (said on their own):
  "delete that"      remove the last bit you said
  "clear all"        remove everything you have said so far
  "cancel"           clear everything and stop listening until "Hey Claude"
  "stop listening"   pause (only "start listening" works while paused)
  "start listening"  resume
"""

import os
import site
import sys

# Installed (packaged) build, or running from source?
FROZEN = getattr(sys, "frozen", False)
# Read-only files that ship with the app: icons, the speech model.
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
# Where settings and the log are written.
if FROZEN:
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Handsoff")
    os.makedirs(DATA_DIR, exist_ok=True)
else:
    DATA_DIR = os.path.dirname(os.path.abspath(__file__))

# Running from source: load the app's own packages, which live next to this file in venv\.
_venv = os.path.join(os.path.dirname(os.path.abspath(__file__)), "venv", "Lib", "site-packages")
if not FROZEN and os.path.isdir(_venv) and _venv not in sys.path:
    site.addsitedir(_venv)
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import ctypes
import queue
import re
import threading
import time
import json
import tkinter as tk
import winsound
from ctypes import wintypes

import customtkinter as ctk
import numpy as np
import sounddevice as sd

import claude_ui

# ---------------------------------------------------------------- settings ---
MODEL_SIZE = "base.en"      # "tiny.en" (fastest), "base.en", "small.en" (most accurate, slower)
SAMPLE_RATE = 16000
FRAME_MS = 30
SILENCE_TO_END_S = 0.9      # pause length that ends a sentence
MIN_SPEECH_S = 0.3
MAX_SEGMENT_S = 30
PRE_ROLL_S = 0.3
AWAKE_TIMEOUT_S = 60        # after "Hey Claude", give up if you say nothing for this long

DEFAULT_WAKE_WORDS = ["Hey Claude", "OK Claude"]
DEFAULT_SEND_WORDS = ["enter"]

# Ways speech recognition tends to spell some words, so they still count.
SOUNDS_LIKE = {
    "claude": ["claude", "claud", "cloud", "clawed", "clyde", "clod", "claudia"],
    "hey": ["hey", "hay", "hi"],
    "ok": ["ok", "okay", "o k"],
    "okay": ["okay", "ok"],
    "enter": ["enter", "inter", "enta"],
    "send": ["send", "sent"],
    "message": ["message", "messages", "massage"],
}


def parse_words(text):
    """'Hey Claude, OK Claude' -> ['Hey Claude', 'OK Claude']"""
    return [w.strip() for w in re.split(r"[,;\n]+", text or "") if w.strip()]


def _phrase_pattern(phrase):
    words = re.findall(r"[a-z0-9']+", phrase.lower())
    if not words:
        return None
    parts = []
    for w in words:
        options = SOUNDS_LIKE.get(w, [w])
        if len(words) == 1 and w == "claude":
            options = ["claude", "claud", "clawed"]  # alone, "cloud" would wake it too easily
        parts.append("(?:" + "|".join(re.escape(o).replace(r"\ ", r"\s*") for o in options) + ")")
    return r"[\s,.!?'-]+".join(parts)


def _alternatives(phrases):
    pats = [p for p in (_phrase_pattern(x) for x in sorted(phrases, key=len, reverse=True)) if p]
    return "|".join(pats) if pats else r"(?!x)x"


def build_wake(phrases):
    """Finds a wake phrase anywhere in a sentence."""
    return re.compile(r"\b(?:" + _alternatives(phrases) + r")\b[\s,.!?]*", re.IGNORECASE)


def build_trigger(phrases):
    """Finds a send phrase as the very last words, with any punctuation around it."""
    return re.compile(r"[\s,]*\b(?:press\s+)?(?:" + _alternatives(phrases) + r")[\s.,;:!?\"']*$",
                      re.IGNORECASE)


TRIGGER = build_trigger(DEFAULT_SEND_WORDS)
WAKE = build_wake(DEFAULT_WAKE_WORDS)
# "switch to <chat name>", "can we move to <chat name>?", "let's go to <chat name> and ..."
# The chat's name runs to the end of the sentence (or an "and"); anything after it carries on.
SWITCH = re.compile(
    r"^\s*(?:(?:can you|could you|can we|could we|shall we|let's|lets|let us|please|okay|ok|so|now|"
    r"i want to|i'd like to|i would like to|we'll|we will|we need to|i need to)[\s,]+)*"
    r"(?:switch|go|change|move|jump|swap|head|hop|take me|take us)\s+(?:over\s+|back\s+)?(?:to|into)\s+"
    r"(?:the\s+)?(?P<name>[^.?!,]+?)\s*(?:chat|channel|session|project)?\s*(?=$|[.?!,]|\s+and\s)",
    re.IGNORECASE)
HALLUCINATIONS = {"", "you", "thank you", "thanks for watching", "thank you for watching", "bye"}

FILLER = {"okay", "ok", "um", "uh", "please", "claude", "yeah", "so", "just", "can", "you"}
CMD_DELETE_LAST = {"delete that", "delete", "delete it", "delete last", "delete the last bit", "delight",
                   "delight that", "scratch that", "undo", "undo that", "remove that"}
CMD_CLEAR_ALL = {"clear all", "clear", "clear it", "clear that", "delete all", "delete everything",
                 "start over", "start again", "clear everything"}
CMD_CANCEL = {"cancel", "cancel that", "never mind", "nevermind", "forget it"}
CMD_PAUSE = {"stop listening", "pause listening"}
CMD_RESUME = {"start listening", "resume listening"}
CMD_READ = {"read that", "read it", "read that out", "read it out", "read that aloud", "read it aloud",
            "read aloud", "read out loud", "read it out loud", "read that out loud", "read the reply",
            "read the answer", "read me that", "read it to me", "read that to me", "read me the reply",
            "read the last message", "read your reply", "read your answer", "read"}
CMD_STOP_READING = {"stop", "stop reading", "stop talking", "stop it", "stop that", "quiet", "be quiet",
                    "pause reading", "shush", "hush", "silence", "that's enough", "thats enough"}
# Stops Claude working on a reply. The ones with "Claude" in them work without the wake word.
CMD_STOP_CLAUDE = {"stop claude", "claude stop", "stop generating", "stop working", "stop the reply",
                   "stop replying", "stop writing", "stop responding", "cancel the reply"}
SCROLL_COMMANDS = {
    "scroll up": "up", "page up": "up", "go up": "up", "scroll up more": "up", "up a bit": "up",
    "scroll down": "down", "page down": "down", "go down": "down", "scroll down more": "down",
    "scroll to the top": "top", "scroll to top": "top", "go to the top": "top", "top of the chat": "top",
    "scroll to the bottom": "bottom", "scroll to bottom": "bottom", "go to the bottom": "bottom",
    "bottom of the chat": "bottom", "back to the bottom": "bottom", "jump to the bottom": "bottom",
}
# "new chat", "start a new chat", "new chat in my website project" (+ anything after carries on)
NEW_CHAT = re.compile(
    r"^\s*(?:(?:can you|could you|can we|could we|let's|lets|let us|please|okay|ok|so|now|"
    r"i want to|i'd like to|we need to)[\s,]+)*"
    r"(?:(?:start|open|make|create|begin)\s+)?(?:a\s+)?(?:brand\s+)?new\s+(?:chat|session|conversation)"
    r"(?:\s+(?:in|for|on|inside)\s+(?:the\s+|my\s+)?(?P<name>[^.?!,]+?)(?:\s+(?:project|folder))?)?"
    r"\s*(?=$|[.?!,]|\s+and\s)",
    re.IGNORECASE)
# Said while dictating: becomes a line break in the message. Only counts as its own phrase
# (a pause before or after it), so "add a newline character" stays as words.
def _break_pattern(words):
    # ...and not after "a"/"the"/"each" ("put each item on a new line" is a sentence, not a command).
    return re.compile(r"(?P<pre>^|[.,;:!?])?\s*(?<!\ba )(?<!\bthe )(?<!\beach )(?<!\bone )\b(?:" + words
                      + r")\b(?P<post>\s*(?:[.,;:!?]+|$))?", re.IGNORECASE)


NEW_PARAGRAPH = _break_pattern(r"(?:new|next)\s+paragraph")
NEW_LINE = _break_pattern(r"new\s*line|next\s+line")

VOICE_COMMANDS = [
    ('"Hey Claude"', "start a message"),
    ('"... enter"', "send it"),
    ('"switch to <chat>"', "change chat"),
    ('"new chat"', "start a fresh chat"),
    ('"new line"', "line break in your message"),
    ('"delete that"', "remove the last bit"),
    ('"clear all"', "remove everything"),
    ('"cancel"', "stop this message"),
    ('"read that"', "read Claude's reply aloud"),
    ('"stop"', "stop reading"),
    ('"stop Claude"', "stop Claude working"),
    ('"scroll up / down"', "move through the chat"),
    ('"stop listening"', "pause (\"start listening\" resumes)"),
]


def spoken_breaks(text):
    """'fix the header, new line, then the footer' -> 'fix the header\\nthen the footer'"""
    def swap(brk):
        def repl(m):
            if m.group("pre") is None and m.group("post") is None:
                return m.group(0)  # in the middle of a sentence: just words
            keep = m.group("pre") if m.group("pre") in (".", "!", "?") else ""  # keep a full stop
            return keep + brk
        return repl
    text = NEW_PARAGRAPH.sub(swap("\n\n"), text)
    return NEW_LINE.sub(swap("\n"), text)

# ------------------------------------------------------ Claude window check ---
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def foreground_exe() -> str:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def is_claude_app(path: str) -> bool:
    path = (path or "").lower()
    if os.path.basename(path) != "claude.exe":
        return False
    # The Claude desktop app (Microsoft Store install or the regular installer).
    return ("\\windowsapps\\claude_" in path
            or "\\anthropicclaude\\" in path
            or "\\programs\\claude\\" in path)


def claude_in_front() -> bool:
    return is_claude_app(foreground_exe())


def exe_of_window(hwnd) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        return buf.value if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(handle)


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def find_claude_window():
    """The Claude app's main window (the most recently used one), even if minimized."""
    found = []

    def visit(hwnd, _):
        if (user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0
                and not user32.GetWindow(hwnd, 4)  # GW_OWNER: skip popups/tooltips
                and is_claude_app(exe_of_window(hwnd))):
            found.append(hwnd)
            return False  # windows come in front-to-back order: first one wins
        return True

    user32.EnumWindows(WNDENUMPROC(visit), 0)
    return found[0] if found else None


def bring_claude_to_front() -> bool:
    if claude_in_front():
        return True
    hwnd = find_claude_window()
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the app you're using hand over focus, so briefly join its input queue.
    front = user32.GetForegroundWindow()
    front_thread = user32.GetWindowThreadProcessId(front, None) if front else 0
    me = kernel32.GetCurrentThreadId()
    attached = bool(front_thread and front_thread != me and user32.AttachThreadInput(me, front_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, front_thread, False)
    for _ in range(20):
        if claude_in_front():
            time.sleep(0.25)  # let Claude put the cursor back in its message box
            return True
        time.sleep(0.05)
    return False


def claude_running() -> bool:
    import psutil
    for p in psutil.process_iter(["name", "exe"]):
        try:
            if (p.info["name"] or "").lower() == "claude.exe" and is_claude_app(p.info["exe"]):
                return True
        except (psutil.Error, OSError):
            pass
    return False


# --------------------------------------------------------------- keyboard ---
VK_CONTROL, VK_V, VK_RETURN = 0x11, 0x56, 0x0D
KEYEVENTF_KEYUP = 0x0002
LOG_PATH = os.path.join(DATA_DIR, "talk_to_claude.log")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
APP_VERSION = "1.4.0"
# Your feedback form's link (e.g. a free Tally form). The Feedback button appears once this is set.
FEEDBACK_URL = "https://tally.so/r/o9GdAb"
# Your Buy Me a Coffee page. The Support button appears once this is set.
SUPPORT_URL = "https://buymeacoffee.com/millzy97"
FOLLOW_OPEN = "Whichever chat is open"


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def key_down(vk):
    user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0), 0, 0)


def key_up(vk):
    user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0), KEYEVENTF_KEYUP, 0)


def paste_and_enter():
    key_down(VK_CONTROL)
    time.sleep(0.03)
    key_down(VK_V)
    time.sleep(0.03)
    key_up(VK_V)
    key_up(VK_CONTROL)
    time.sleep(0.25)
    key_down(VK_RETURN)
    time.sleep(0.03)
    key_up(VK_RETURN)


# Soft chimes: (note frequencies, start of each note in seconds). Gentle sine tones, not beeps.
CHIMES = {
    "wake":   ([659.3, 880.0], [0.0, 0.09]),           # E5 -> A5, rising: "I'm listening"
    "send":   ([880.0, 659.3], [0.0, 0.09]),           # A5 -> E5, falling: "sent"
    "switch": ([587.3, 740.0, 880.0], [0.0, 0.07, 0.14]),  # D5 F#5 A5, a little arpeggio
    "delete": ([440.0], [0.0]),                        # one soft low note
    "error":  ([311.1, 293.7], [0.0, 0.12]),           # two low notes, falling
}
_chime_cache: dict = {}


def _chime_wav(kind):
    """Builds a short, quiet chime as WAV bytes: sine + a touch of overtone, soft attack, long fade."""
    import io
    import wave
    freqs, starts = CHIMES[kind]
    rate, note_len = 44100, 0.42
    total = int(rate * (starts[-1] + note_len))
    out = np.zeros(total, dtype=np.float32)
    t = np.arange(int(rate * note_len)) / rate
    envelope = np.minimum(t / 0.012, 1.0) * np.exp(-t * 7.5)   # 12 ms fade-in, smooth decay
    for f, s in zip(freqs, starts):
        tone = (np.sin(2 * np.pi * f * t) + 0.18 * np.sin(2 * np.pi * 2 * f * t)) * envelope
        i = int(rate * s)
        out[i:i + len(tone)] += tone[: total - i]
    out *= 0.22 / max(1e-6, np.abs(out).max())                  # quiet
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((out * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


def beep(kind):
    if kind not in CHIMES:
        return

    def play():
        try:
            if kind not in _chime_cache:
                _chime_cache[kind] = _chime_wav(kind)
            winsound.PlaySound(_chime_cache[kind], winsound.SND_MEMORY)
        except Exception:
            pass
    threading.Thread(target=play, daemon=True).start()


def normalize(text: str) -> str:
    return re.sub(r"[^a-z' ]", "", text.lower()).strip()


def command_of(text: str):
    """The voice command a short utterance is, or None. Ignores filler like 'okay' or 'please'."""
    words = normalize(text).split()
    if len(words) > 6:
        return None
    core = " ".join(w for w in words if w not in FILLER) or " ".join(words)
    full = " ".join(words)
    with_claude = " ".join(w for w in words if w not in FILLER - {"claude"})
    if full in CMD_STOP_CLAUDE or with_claude in CMD_STOP_CLAUDE:
        return "stop_claude"
    for phrase in (full, core):
        if phrase in SCROLL_COMMANDS:
            return "scroll_" + SCROLL_COMMANDS[phrase]
    for name, phrases in (("pause", CMD_PAUSE), ("resume", CMD_RESUME), ("cancel", CMD_CANCEL),
                          ("clear", CMD_CLEAR_ALL), ("delete", CMD_DELETE_LAST), ("read", CMD_READ),
                          ("stop_reading", CMD_STOP_READING)):
        if full in phrases or core in phrases:
            return name
    return None


# -------------------------------------------------------------------- app ---
APP_DIR = RES_DIR

# Warm dark palette.
BG = "#1b1a18"
CARD = "#262522"
CARD_HOVER = "#302e2a"
LINE = "#34322e"
FG = "#f3f0e8"
MUTED = "#9b978d"
FAINT = "#6f6b63"
ACCENT = "#d97757"
ACCENT_HOVER = "#c4653f"
GREEN = "#7cc48a"
AMBER = "#e3b25a"
FONT = "Segoe UI"


class App:
    def __init__(self):
        # Own taskbar identity, so Windows shows this app's icon instead of Python's.
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Handsoff.Voice")
        except Exception:
            pass
        ctk.set_appearance_mode("dark")
        self.root = ctk.CTk(fg_color=BG)
        self.root.title("Handsoff")
        icon = os.path.join(APP_DIR, "talk_to_claude.ico")
        if os.path.exists(icon):
            self.root.iconbitmap(icon)
            self.root.after(250, lambda: self.root.iconbitmap(icon))  # CTk resets it once on start
        self.root.geometry("400x430")
        self.root.minsize(360, 400)
        self.root.attributes("-topmost", True)

        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self.audio_queue: "queue.Queue[np.ndarray]" = queue.Queue()
        self.enabled = True
        self.paused_by_voice = False
        self.use_wake_word = tk.BooleanVar(value=True)
        self.wake_word_on = True          # copy of the switch the mic thread can read
        self.claude_is_running = claude_running()
        self.awake = False
        self.last_speech_at = 0.0
        self.chunks: list[str] = []
        self.model = None
        self.hint_text = ""
        self.picker = None

        self.settings = self.load_settings()
        self.pinned = self.settings.get("pinned_chat")  # None = whichever chat is open
        # Reading replies aloud (with the Claude app's own Read aloud button).
        self.read_replies = tk.BooleanVar(value=bool(self.settings.get("read_replies", False)))
        self.reading = False          # Claude is reading out loud: ignore its voice on the mic
        self.read_started_at = 0.0
        self.read_job = 0             # bumped to cancel a pending "read it when Claude finishes"
        self.current_title = None
        self.apply_words(self.settings.get("wake_words"), self.settings.get("send_words"))

        self.build_header()
        self.build_target_card()
        self.build_transcript_card()
        self.build_footer()

        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.seen_claude = False
        self.claude_missing_checks = 0

        self.set_status("Loading speech model...", MUTED)
        self.update_target_label()
        self.show_chunks()
        threading.Thread(target=self.load_model, daemon=True).start()
        self.root.after(100, self.pump_ui)
        self.root.after(300, self.refresh_status)
        self.root.after(1000, self.watch_claude)
        if not self.settings.get("seen_guide"):  # first run: show how it works
            self.root.after(1200, self.open_guide)

    # ---- minimize
    def minimize(self):
        self.close_picker()
        self.root.iconify()  # to the taskbar; the microphone keeps listening

    # ---- how to use
    def open_guide(self):
        if getattr(self, "guide", None) is not None and self.guide.winfo_exists():
            self.guide.deiconify()
            self.guide.lift()
            self.guide.focus_force()
            return
        g = ctk.CTkToplevel(self.root, fg_color=BG)
        g.title("How to use Handsoff")
        g.geometry(f"440x600+{self.root.winfo_rootx() + 30}+{self.root.winfo_rooty() + 30}")
        g.attributes("-topmost", True)
        icon = os.path.join(APP_DIR, "talk_to_claude.ico")
        if os.path.exists(icon):
            g.after(250, lambda: g.iconbitmap(icon))
        self.guide = g

        ctk.CTkLabel(g, text="How to use Handsoff", font=(FONT, 18, "bold"), text_color=FG,
                     anchor="w").pack(fill="x", padx=22, pady=(18, 2))
        ctk.CTkLabel(g, text="Talk to Claude without touching your keyboard.", font=(FONT, 12),
                     text_color=MUTED, anchor="w").pack(fill="x", padx=22, pady=(0, 10))
        body = ctk.CTkScrollableFrame(g, fg_color="transparent", scrollbar_button_color=LINE)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        wake, send = self.wake_words[0], self.send_words[0]
        sections = [
            ("1", "Start a message", [
                f'Have the Claude app open, then say "{wake}".',
                "You'll hear a soft rising chime and the dot turns green: it's listening.",
            ]),
            ("2", "Talk, then send", [
                "Talk normally. Pauses are fine; it keeps adding to your message.",
                f'Finish with "{send}" as your last word to send it.',
                "Or click Send now. The message goes into Claude and Enter is pressed for you.",
                'Say "new line" or "new paragraph" to break up a longer message.',
            ]),
            ("3", "Hear Claude's reply", [
                f'Say "{wake}, read that" to hear Claude\'s latest reply.',
                'Or click ⚙ and turn on "Read replies aloud": each reply is read out '
                "as soon as Claude finishes.",
                'Say "stop" to stop it. A headset works best.',
                '"Scroll up", "scroll down", "go to the top" or "go to the bottom" move through the chat.',
                'Say "stop Claude" to stop Claude while it\'s working on a reply.',
            ]),
            ("4", "Change chats and projects", [
                'Say "switch to" plus a chat name: "switch to job tracker".',
                'Natural works too: "can we move to …", "let\'s go to …".',
                "Say a project name to open its newest chat.",
                'Say "new chat" for a fresh chat, or "new chat in" plus a project name.',
                "Keep talking after the name and it goes to that chat.",
            ]),
            ("5", "Lock one chat", [
                "Click the name under SENDING TO and pick a chat.",
                "It always sends there, even if you're looking at another chat.",
                'Pick "Follow the open chat" to unlock.',
            ]),
            ("6", "Fix mistakes", [
                '"delete that" removes the last bit. "clear all" removes everything.',
                '"cancel" drops the message and stops listening.',
                "Or use the Undo and Clear buttons.",
            ]),
            ("7", "Your own words", [
                "Click ⚙ to set your own wake words and send words,",
                'e.g. "Computer" to start and "send it" to send. Separate with commas.',
            ]),
            ("8", "Good to know", [
                '"stop listening" pauses; "start listening" resumes.',
                "– minimizes to the taskbar and it keeps listening.",
                "It only works while the Claude app is open, and only types into Claude.",
                "Speech recognition runs on your PC. Nothing you say is sent anywhere "
                "except the messages you send to Claude.",
            ]),
        ]
        for num, title, lines in sections:
            card = ctk.CTkFrame(body, fg_color=CARD, corner_radius=8)
            card.pack(fill="x", padx=6, pady=5)
            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 2))
            ctk.CTkLabel(top, text=num, width=22, height=22, corner_radius=5, fg_color=ACCENT,
                         text_color="#ffffff", font=(FONT, 11, "bold")).pack(side="left")
            ctk.CTkLabel(top, text=title, font=(FONT, 13, "bold"), text_color=FG,
                         anchor="w").pack(side="left", padx=(10, 0))
            for line in lines:
                ctk.CTkLabel(card, text="•  " + line, font=(FONT, 12), text_color=MUTED, anchor="w",
                             justify="left", wraplength=320).pack(fill="x", padx=(46, 14))
            ctk.CTkFrame(card, fg_color="transparent", height=8).pack()

        def done():
            self.settings["seen_guide"] = True
            self.write_settings()
            g.destroy()
        ctk.CTkButton(g, text="Got it", command=done, height=36, corner_radius=5, font=(FONT, 13, "bold"),
                      fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff").pack(pady=(4, 16))
        g.protocol("WM_DELETE_WINDOW", done)
        g.after(300, lambda: (g.lift(), g.focus_force()))  # in front of the main window

    # ---- feedback
    def open_feedback(self):
        if getattr(self, "fb", None) is not None and self.fb.winfo_exists():
            self.fb.lift()
            return
        w = ctk.CTkToplevel(self.root, fg_color=BG)
        w.title("Send feedback")
        w.geometry(f"380x360+{self.root.winfo_rootx() + 20}+{self.root.winfo_rooty() + 40}")
        w.attributes("-topmost", True)
        self.fb = w
        ctk.CTkLabel(w, text="Send feedback", font=(FONT, 17, "bold"), text_color=FG,
                     anchor="w").pack(fill="x", padx=20, pady=(16, 0))
        ctk.CTkLabel(w, text="Ideas, bugs, anything. It all helps make Handsoff better.",
                     font=(FONT, 12), text_color=MUTED, anchor="w").pack(fill="x", padx=20, pady=(0, 10))
        kind = ctk.CTkSegmentedButton(w, values=["Idea", "Bug", "Other"], font=(FONT, 12),
                                      selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                      unselected_color=CARD, unselected_hover_color=CARD_HOVER, fg_color=CARD)
        kind.set("Idea")
        kind.pack(fill="x", padx=20)
        text = ctk.CTkTextbox(w, height=150, corner_radius=10, font=(FONT, 12), fg_color=CARD,
                              border_color=LINE, border_width=1, text_color=FG)
        text.pack(fill="both", expand=True, padx=20, pady=10)
        note = ctk.CTkLabel(w, text="", font=(FONT, 11), text_color=MUTED)
        note.pack()

        def send():
            message = text.get("1.0", "end").strip()
            if not message:
                note.configure(text="Write something first 🙂", text_color=AMBER)
                return
            import urllib.parse
            import webbrowser
            params = urllib.parse.urlencode({"type": kind.get(), "message": message,
                                             "version": APP_VERSION})
            sep = "&" if "?" in FEEDBACK_URL else "?"
            # The form opens filled in; the text is also copied in case the form can't prefill.
            self.root.clipboard_clear()
            self.root.clipboard_append(message)
            webbrowser.open(FEEDBACK_URL + sep + params)
            log("feedback form opened")
            w.destroy()
            self.set_last("Thanks for the feedback! 🙏")
        ctk.CTkButton(w, text="Send feedback", command=send, height=36, corner_radius=5,
                      font=(FONT, 13, "bold"), fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      text_color="#ffffff").pack(pady=(2, 16))
        w.after(300, lambda: (w.lift(), text.focus_set()))
        threading.Thread(target=self.watch_current_chat, daemon=True).start()

    # ---- layout
    def build_header(self):
        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 10))
        png = os.path.join(APP_DIR, "talk_to_claude.png")
        if os.path.exists(png):
            from PIL import Image
            img = ctk.CTkImage(Image.open(png), size=(38, 38))
            ctk.CTkLabel(head, image=img, text="").pack(side="left", padx=(0, 12))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(titles, text="Handsoff", font=(FONT, 16, "bold"), text_color=FG,
                     anchor="w", height=20).pack(fill="x")
        status_row = ctk.CTkFrame(titles, fg_color="transparent")
        status_row.pack(fill="x")
        self.status_dot = ctk.CTkLabel(status_row, text="●", font=(FONT, 11), text_color=MUTED,
                                       width=12, height=18)
        self.status_dot.pack(side="left")
        self.status = ctk.CTkLabel(status_row, text="", font=(FONT, 12), text_color=MUTED,
                                   anchor="w", height=18)
        self.status.pack(side="left", padx=(4, 0))
        self.power = ctk.CTkSwitch(head, text="", width=44, command=self.toggle,
                                   progress_color=ACCENT, button_color=FG, button_hover_color="#ffffff",
                                   fg_color=LINE)
        self.power.select()
        self.power.pack(side="right")
        # Minimize to the taskbar: the window gets out of the way, listening carries on.
        ctk.CTkButton(head, text="–", width=28, height=28, corner_radius=5, font=(FONT, 15, "bold"),
                      fg_color="transparent", hover_color=CARD, text_color=MUTED,
                      command=self.minimize).pack(side="right", padx=(0, 8))

    def build_target_card(self):
        card = ctk.CTkFrame(self.root, fg_color=CARD, corner_radius=8)
        card.pack(fill="x", padx=16, pady=(0, 10))
        ctk.CTkLabel(card, text="SENDING TO", font=(FONT, 10, "bold"), text_color=FAINT,
                     anchor="w", height=14).pack(fill="x", padx=16, pady=(12, 0))
        self.target_btn = ctk.CTkButton(card, text="", font=(FONT, 14, "bold"), text_color=FG,
                                        fg_color="transparent", hover_color=CARD_HOVER, anchor="w",
                                        height=34, corner_radius=8, command=self.open_picker)
        self.target_btn.pack(fill="x", padx=8, pady=(2, 0))
        self.target_sub = ctk.CTkLabel(card, text="", font=(FONT, 11), text_color=MUTED,
                                       anchor="w", height=16)
        self.target_sub.pack(fill="x", padx=16, pady=(0, 12))

    def build_transcript_card(self):
        card = ctk.CTkFrame(self.root, fg_color=CARD, corner_radius=8)
        card.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(top, text="YOUR MESSAGE", font=(FONT, 10, "bold"), text_color=FAINT,
                     height=24).pack(side="left")
        small = dict(width=58, height=24, corner_radius=5, font=(FONT, 11), text_color=MUTED,
                     fg_color="transparent", hover_color=CARD_HOVER, border_width=1, border_color=LINE)
        ctk.CTkButton(top, text="Clear", command=self.clear_all, **small).pack(side="right")
        ctk.CTkButton(top, text="Undo", command=self.delete_last, **small).pack(side="right", padx=(0, 6))
        self.heard = ctk.CTkLabel(card, text="", font=(FONT, 13), text_color=FG, anchor="nw",
                                  justify="left", wraplength=330)
        self.heard.pack(fill="both", expand=True, padx=16, pady=(6, 4))
        card.bind("<Configure>", lambda e: self.heard.configure(wraplength=max(200, e.width - 40)))
        self.send_btn = ctk.CTkButton(card, text="Send", command=self.send_buffer, width=84,
                                      height=32, corner_radius=5, font=(FONT, 12, "bold"),
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff")
        self.send_btn.pack(anchor="e", padx=14, pady=(0, 14))

    def build_footer(self):
        foot = ctk.CTkFrame(self.root, fg_color="transparent")
        foot.pack(fill="x", padx=18, pady=(0, 12))
        self.last = ctk.CTkLabel(foot, text="", font=(FONT, 11), text_color=MUTED, anchor="w",
                                 justify="left", wraplength=300)
        self.last.pack(side="left", fill="x", expand=True)
        round_btn = dict(width=28, height=28, corner_radius=5, fg_color=CARD, hover_color=CARD_HOVER,
                         text_color=MUTED)
        ctk.CTkButton(foot, text="⚙", font=(FONT, 14), command=self.toggle_help,
                      **round_btn).pack(side="right")
        ctk.CTkButton(foot, text="?", font=(FONT, 13, "bold"), command=self.open_guide,
                      **round_btn).pack(side="right", padx=(0, 6))
        if FEEDBACK_URL:  # shown once a feedback form link is set
            ctk.CTkButton(foot, text="Feedback", font=(FONT, 11), command=self.open_feedback,
                          **{**round_btn, "width": 74}).pack(side="right", padx=(0, 6))
        if SUPPORT_URL:  # shown once a Buy Me a Coffee link is set
            ctk.CTkButton(foot, text="Support ♥", font=(FONT, 11), command=self.open_support,
                          **{**round_btn, "width": 78, "text_color": ACCENT}).pack(side="right", padx=(0, 6))

        # Hidden until "?" is clicked: settings and voice commands.
        self.help = ctk.CTkFrame(self.root, fg_color=CARD, corner_radius=8)
        ctk.CTkSwitch(self.help, text="Wait for a wake word", variable=self.use_wake_word,
                      command=self.wake_mode_changed, font=(FONT, 12), text_color=FG,
                      progress_color=ACCENT, button_color=FG, fg_color=LINE).pack(anchor="w", padx=16, pady=(12, 6))
        ctk.CTkSwitch(self.help, text="Read replies aloud", variable=self.read_replies,
                      command=self.read_mode_changed, font=(FONT, 12), text_color=FG,
                      progress_color=ACCENT, button_color=FG, fg_color=LINE).pack(anchor="w", padx=16, pady=(0, 10))

        entry_style = dict(height=32, corner_radius=8, font=(FONT, 12), fg_color=BG, border_color=LINE,
                           border_width=1, text_color=FG)
        ctk.CTkLabel(self.help, text="WAKE WORDS  ·  start listening", font=(FONT, 10, "bold"),
                     text_color=FAINT, anchor="w", height=14).pack(fill="x", padx=16)
        self.wake_entry = ctk.CTkEntry(self.help, **entry_style)
        self.wake_entry.insert(0, ", ".join(self.wake_words))
        self.wake_entry.pack(fill="x", padx=16, pady=(3, 8))
        ctk.CTkLabel(self.help, text="SEND WORDS  ·  say last to send", font=(FONT, 10, "bold"),
                     text_color=FAINT, anchor="w", height=14).pack(fill="x", padx=16)
        self.send_entry = ctk.CTkEntry(self.help, **entry_style)
        self.send_entry.insert(0, ", ".join(self.send_words))
        self.send_entry.pack(fill="x", padx=16, pady=(3, 2))
        self.words_note = ctk.CTkLabel(self.help, text="Separate with commas  ·  press Enter to save",
                                       font=(FONT, 10), text_color=FAINT, anchor="w", height=14)
        self.words_note.pack(fill="x", padx=16, pady=(0, 10))
        for entry in (self.wake_entry, self.send_entry):
            entry.bind("<Return>", lambda e: self.save_words())
            entry.bind("<FocusOut>", lambda e: self.save_words(quiet=True))

        ctk.CTkLabel(self.help, text="VOICE COMMANDS", font=(FONT, 10, "bold"), text_color=FAINT,
                     anchor="w").pack(fill="x", padx=16)
        self.command_labels = []
        for said, does in VOICE_COMMANDS:
            row = ctk.CTkFrame(self.help, fg_color="transparent")
            row.pack(fill="x", padx=16)
            lab = ctk.CTkLabel(row, text=said, font=(FONT, 12, "bold"), text_color=FG, anchor="w",
                               width=150, height=20)
            lab.pack(side="left")
            self.command_labels.append(lab)
            ctk.CTkLabel(row, text=does, font=(FONT, 12), text_color=MUTED, anchor="w",
                         height=20).pack(side="left")
        ctk.CTkFrame(self.help, fg_color="transparent", height=10).pack()
        self.help_open = False
        self.refresh_command_labels()

    # ---- custom wake and send words
    def apply_words(self, wake_words, send_words):
        self.wake_words = wake_words or list(DEFAULT_WAKE_WORDS)
        self.send_words = send_words or list(DEFAULT_SEND_WORDS)
        self.wake_re = build_wake(self.wake_words)
        self.trigger_re = build_trigger(self.send_words)
        # Nudge the speech model towards these exact words.
        self.base_hotwords = ". ".join(self.wake_words + self.send_words
                                       + ["Delete that", "Switch to", "Read that", "New chat", "New line",
                                          "Scroll up", "Stop Claude"]) + "."
        self.update_hotwords()

    def update_hotwords(self):
        names = getattr(self, "name_hints", "")
        self.hotwords = self.base_hotwords + (" " + names if names else "")

    def save_words(self, quiet=False):
        wake, send = parse_words(self.wake_entry.get()), parse_words(self.send_entry.get())
        if wake == self.wake_words and send == self.send_words:
            return
        self.apply_words(wake, send)
        self.settings["wake_words"], self.settings["send_words"] = self.wake_words, self.send_words
        self.write_settings()
        self.refresh_command_labels()
        self.show_chunks()
        log(f"words saved: wake={self.wake_words} send={self.send_words}")
        if not quiet:
            self.words_note.configure(text="Saved ✓", text_color=GREEN)
            self.root.after(1800, lambda: self.words_note.configure(
                text="Separate with commas  ·  press Enter to save", text_color=FAINT))
        self.root.focus_set()

    def refresh_command_labels(self):
        if hasattr(self, "command_labels"):
            self.command_labels[0].configure(text=f'"{self.wake_words[0]}"')
            self.command_labels[1].configure(text=f'"... {self.send_words[0]}"')

    def open_support(self):
        import webbrowser
        webbrowser.open(SUPPORT_URL)
        log("support page opened")
        self.set_last("Thank you! ☕")

    def toggle_help(self):
        self.help_open = not self.help_open
        scale = ctk.ScalingTracker.get_window_scaling(self.root) or 1.0
        w, h = self.root.winfo_width() / scale, self.root.winfo_height() / scale
        if self.help_open:
            self.help.pack(fill="x", padx=16, pady=(0, 14))
            self.root.update_idletasks()
            # Grow by however tall the settings are, but never past the bottom of the screen.
            want = self.help.winfo_reqheight() / scale + 14
            room = self.root.winfo_screenheight() / scale - 90 - h
            self.help_extra = max(0, min(want, room))
            self.root.geometry(f"{int(w)}x{int(h + self.help_extra)}")
        else:
            self.help.pack_forget()
            self.root.geometry(f"{int(w)}x{int(max(400, h - getattr(self, 'help_extra', 0)))}")

    # ---- small helpers the rest of the app uses
    def set_status(self, text, color=MUTED, hint=None):
        self.status.configure(text=text, text_color=color)
        self.status_dot.configure(text_color=color)
        if hint is not None and hint != self.hint_text:
            self.hint_text = hint
            self.show_chunks()

    def set_last(self, text):
        self.last.configure(text=text)

    # ---- chat picker popup
    def open_picker(self):
        if self.picker is not None:
            self.close_picker()
            return
        hwnd = find_claude_window()
        titles = [t for t, _ in claude_ui.list_chats(hwnd)] if hwnd else []
        if self.pinned and self.pinned not in titles:
            titles.insert(0, self.pinned)

        pop = ctk.CTkToplevel(self.root, fg_color=LINE)
        pop.overrideredirect(True)
        pop.attributes("-topmost", True)
        x = self.target_btn.winfo_rootx()
        y = self.target_btn.winfo_rooty() + self.target_btn.winfo_height() + 4
        width = self.target_btn.winfo_width()
        height = min(340, 64 + 36 * max(len(titles), 1) + 12)
        pop.geometry(f"{width}x{height}+{x}+{y}")
        inner = ctk.CTkFrame(pop, fg_color=CARD, corner_radius=0)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        def row(parent, text, sub, chosen, value):
            b = ctk.CTkButton(parent, text=("✓  " if chosen else "     ") + text, anchor="w",
                              font=(FONT, 12, "bold" if chosen else "normal"),
                              text_color=ACCENT if chosen else FG, fg_color="transparent",
                              hover_color=CARD_HOVER, height=32, corner_radius=8,
                              command=lambda: self.pick_chat(value))
            b.pack(fill="x", padx=6, pady=1)
            if sub:
                ctk.CTkLabel(parent, text=sub, font=(FONT, 10), text_color=FAINT, anchor="w",
                             height=12).pack(fill="x", padx=38, pady=(0, 4))

        row(inner, "Follow the open chat", "Sends to whichever chat is on screen", self.pinned is None, None)
        ctk.CTkFrame(inner, fg_color=LINE, height=1).pack(fill="x", padx=10, pady=4)
        lst = ctk.CTkScrollableFrame(inner, fg_color="transparent", scrollbar_button_color=LINE)
        lst.pack(fill="both", expand=True, padx=0, pady=(0, 6))
        if not titles:
            ctk.CTkLabel(lst, text="No chats found in Claude's sidebar", font=(FONT, 11),
                         text_color=MUTED).pack(pady=8)
        for t in titles:
            row(lst, t, None, t == self.pinned, t)

        pop.bind("<Escape>", lambda e: self.close_picker())
        pop.bind("<FocusOut>", lambda e: self.root.after(150, self._close_if_unfocused))
        pop.focus_force()
        self.picker = pop

    def _close_if_unfocused(self):
        if self.picker is not None:
            focused = self.root.focus_get()
            if focused is None or not str(focused).startswith(str(self.picker)):
                self.close_picker()

    def close_picker(self):
        if self.picker is not None:
            self.picker.destroy()
            self.picker = None

    def pick_chat(self, title):
        self.close_picker()
        self.set_pinned(title)
        log(f"talk to: {self.pinned or 'whichever chat is open'}")

    def watch_current_chat(self):
        # Keep "Sending to:" up to date with the chat open in Claude.
        with claude_ui.auto.UIAutomationInitializerInThread():
            last, ticks = None, 0
            while True:
                title = None
                if self.claude_is_running:
                    try:
                        hwnd = find_claude_window()
                        title = claude_ui.current_chat(hwnd) if hwnd else None
                    except Exception:  # Claude redrew mid-read: just try again next time
                        title = last
                if title != last:
                    self.ui_queue.put(("chat", title))
                    last = title
                # Is Claude reading out loud (also when you clicked Read aloud yourself)?
                if self.claude_is_running:
                    try:
                        hwnd = find_claude_window()
                        reading = bool(hwnd) and claude_ui.is_reading(hwnd)
                        if reading != self.reading:
                            self.ui_queue.put(("reading", reading))
                    except Exception:
                        pass
                # Every ~30 s, teach the speech model the chat and project names in the sidebar,
                # so unusual chat names are recognised correctly.
                ticks += 1
                if ticks % 20 == 1 and self.claude_is_running:
                    try:
                        hwnd = find_claude_window()
                        if hwnd:
                            names = [t for t, _ in claude_ui.list_chats(hwnd)]
                            names += [re.sub(r"[-_]+", " ", f) for f in claude_ui.list_projects(hwnd)]
                            hint = ", ".join(dict.fromkeys(n for n in names if n != "No folder"))
                            self.name_hints = hint[:400]
                            self.update_hotwords()
                    except Exception:
                        pass
                time.sleep(1.5)

    def quit(self):
        self.root.destroy()
        os._exit(0)  # stop the microphone thread right away

    def watch_claude(self):
        # Close by itself once the Claude app has been closed.
        def check():
            self.ui_queue.put(("claude", claude_running()))
        threading.Thread(target=check, daemon=True).start()
        self.root.after(3000, self.watch_claude)

    # ---- the text so far
    def show_chunks(self):
        if self.chunks:
            self.heard.configure(text=" ".join(self.chunks), text_color=FG, font=(FONT, 13))
        else:  # empty: show what to do next, faintly
            self.heard.configure(text=self.hint_text, text_color=FAINT, font=(FONT, 13, "italic"))

    def delete_last(self):
        if self.chunks:
            removed = self.chunks.pop()
            self.set_last("Deleted: " + removed)
            beep("delete")
        self.show_chunks()

    def clear_all(self):
        if self.chunks:
            beep("delete")
        self.chunks = []
        self.show_chunks()
        self.set_last("Cleared.")

    def go_idle(self):
        self.awake = False
        self.chunks = []
        self.show_chunks()

    # ---- on/off
    def toggle(self):
        self.enabled = bool(self.power.get())
        self.paused_by_voice = False
        if not self.enabled:
            self.go_idle()

    def wake_mode_changed(self):
        self.awake = False
        self.wake_word_on = self.use_wake_word.get()

    def read_mode_changed(self):
        self.settings["read_replies"] = bool(self.read_replies.get())
        self.write_settings()
        if not self.read_replies.get():
            self.read_job += 1  # forget any reply waiting to be read
        log(f"read replies aloud: {self.settings['read_replies']}")

    # ---- reading replies aloud
    def read_reply(self, wait_if_busy=True):
        """Presses Read aloud on Claude's newest reply (or, if Claude is still replying, once it's done)."""
        hwnd = find_claude_window()
        if wait_if_busy and hwnd and claude_ui.claude_busy(hwnd):
            self.set_last("Claude is still replying. It'll be read out when it's done.")
            self.read_when_done(claude_ui.current_chat(hwnd), asked=True)
            return
        if hwnd and claude_ui.read_last_reply(hwnd):
            self.reading, self.read_started_at = True, time.time()
            self.set_last('Reading Claude\'s reply. Say "stop" to stop.')
            log("reading reply aloud")
        else:
            beep("error")
            self.set_last("There's no reply to read yet.")

    def stop_reading(self):
        self.read_job += 1
        hwnd = find_claude_window()
        if hwnd:
            claude_ui.stop_reading(hwnd)
        self.reading = False
        self.set_last("Stopped reading.")
        log("stopped reading")

    def read_when_done(self, chat, asked=False):
        """Wait for Claude to finish replying, then read the reply (asked: you said "read that")."""
        self.read_job += 1
        job = self.read_job

        def wait():
            with claude_ui.auto.UIAutomationInitializerInThread():
                hwnd = find_claude_window()
                start = time.time()
                # Give Claude a moment to start, then wait until it has been quiet for 2 seconds.
                while time.time() - start < 12 and job == self.read_job:
                    if claude_ui.claude_busy(hwnd):
                        break
                    time.sleep(0.4)
                quiet_since = None
                while job == self.read_job and time.time() - start < 30 * 60:
                    if claude_ui.claude_busy(hwnd):
                        quiet_since = None
                    elif quiet_since is None:
                        quiet_since = time.time()
                    elif time.time() - quiet_since >= 2.0:
                        self.ui_queue.put(("read", (job, chat, asked)))
                        return
                    time.sleep(0.6)
        threading.Thread(target=wait, daemon=True).start()

    def mic_allowed(self):
        """Called from the mic thread. With "Hey Claude" on, any window works as long as the
        Claude app is open; without it, only while Claude is the window in front."""
        if not self.enabled or not self.claude_is_running:
            return False
        return self.wake_word_on or claude_in_front()

    def listening_now(self):
        return not self.use_wake_word.get() or self.awake

    def refresh_status(self):
        if self.awake and self.use_wake_word.get() and time.time() - self.last_speech_at > AWAKE_TIMEOUT_S:
            log("gave up waiting, back to idle")
            self.go_idle()
            self.set_last("Stopped listening (nothing said for a while).")
        if self.model is None:
            pass
        elif not self.enabled:
            self.set_status("Off", FAINT, "Voice is switched off.")
        elif self.paused_by_voice:
            self.set_status("Paused", AMBER, 'Say "start listening" to resume.')
        elif self.reading:
            self.set_status("Claude is reading", ACCENT, 'Say "stop" to stop it.')
        elif not self.claude_is_running:
            self.set_status("Claude app isn't open", FAINT, "Open the Claude app to use voice.")
        elif not self.use_wake_word.get() and not claude_in_front():
            self.set_status("Waiting for the Claude window", FAINT,
                            "Bring Claude to the front, then start talking.")
        elif self.listening_now():
            self.set_status("Listening", GREEN, f'Go ahead, then say "{self.send_words[0]}" to send.')
        else:
            wake = self.wake_words[0]
            self.set_status(f'Say "{wake}"', ACCENT, f'Say "{wake}" to start a message.')
        self.root.after(300, self.refresh_status)

    def pump_ui(self):
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "status":
                    self.set_status(payload)
                elif kind == "text":
                    self.handle_text(payload)
                elif kind == "chat":
                    self.current_title = payload
                    self.update_target_label()
                elif kind == "reading":
                    # Right after pressing Read aloud, Claude may not show Pause yet: trust it a moment.
                    if payload or time.time() - self.read_started_at > 4:
                        self.reading = payload
                elif kind == "read":
                    job, chat, asked = payload
                    # Still the newest request, still on that chat, and you're not mid-sentence.
                    if (job == self.read_job and (asked or self.read_replies.get()) and not self.reading
                            and chat == self.current_title and not self.chunks):
                        self.read_reply(wait_if_busy=False)
                elif kind == "claude":
                    self.claude_is_running = payload
                    if payload:
                        self.seen_claude, self.claude_missing_checks = True, 0
                    elif self.seen_claude:
                        self.claude_missing_checks += 1
                        if self.claude_missing_checks >= 2:  # gone for ~6 seconds
                            self.quit()
                            return
        except queue.Empty:
            pass
        self.root.after(50, self.pump_ui)

    # ---- what to do with a finished sentence
    def handle_text(self, text):
        said = normalize(text)
        if said in HALLUCINATIONS:
            return
        cmd = command_of(text)
        log(f"heard: {text!r}  (awake: {self.listening_now()}, command: {cmd}, "
            f"ends with send word: {bool(self.trigger_re.search(text))})")

        if self.paused_by_voice:
            if cmd == "resume":
                self.paused_by_voice = False
            return
        if cmd == "pause":
            self.paused_by_voice = True
            self.go_idle()
            return

        # "Stop Claude" works any time, without the wake word (only when it's said with "Claude").
        if cmd == "stop_claude" and "claude" in said.split():
            if self.reading:
                self.stop_reading()
            self.press_stop()
            return
        # While Claude reads out loud the mic hears it too: only "stop", or the wake word, count.
        if cmd == "stop_reading" and self.reading:
            self.stop_reading()
            return
        if self.reading:
            if not self.wake_re.search(text):
                return  # Claude's own voice coming through the speakers
            self.stop_reading()  # "Hey Claude" talks over it: stop reading and listen

        if not self.listening_now():
            match = self.wake_re.search(text)
            if not match:
                return  # not talking to Claude: ignore completely
            self.awake = True
            self.last_speech_at = time.time()
            beep("wake")
            self.set_last(f'Heard "{match.group(0).strip(" ,.!?")}" - listening.')
            text = text[match.end():].strip()
            if not text:
                return
            cmd = command_of(text)
        else:
            # Already listening: an extra "Hey Claude" at the start isn't part of the message.
            again = self.wake_re.match(text)
            if again:
                text = text[again.end():].strip()
                self.last_speech_at = time.time()
                if not text:
                    return
                cmd = command_of(text)

        self.last_speech_at = time.time()
        self.set_last("Heard: " + text)
        if cmd in ("stop_claude", "stop_reading"):
            # "Hey Claude, stop" while Claude is working stops it.
            if self.press_stop(quiet=cmd == "stop_reading") or cmd == "stop_claude":
                return
            cmd = None  # Claude isn't working: a plain "stop" is just part of your message
        if cmd and cmd.startswith("scroll_"):
            where = cmd[len("scroll_"):]
            hwnd = find_claude_window()
            if hwnd and claude_ui.scroll_chat(hwnd, where):
                self.set_last({"up": "Scrolled up.", "down": "Scrolled down.", "top": "Top of the chat.",
                               "bottom": "Bottom of the chat."}[where])
            else:
                beep("error")
                self.set_last("Couldn't scroll the chat.")
            return
        if cmd == "delete":
            self.delete_last()
            return
        if cmd == "clear":
            self.clear_all()
            return
        if cmd == "cancel":
            self.go_idle()
            self.set_last("Cancelled.")
            beep("delete")
            return
        if cmd == "read" and not self.chunks:
            self.read_reply()
            if self.use_wake_word.get():
                self.awake = False
            return
        new = NEW_CHAT.match(text)
        if new:
            project = self.trigger_re.sub("", new.group("name") or "").strip()
            started = self.start_new_chat(project)
            rest = re.sub(r"^[\s.,!?]*(?:and\s+)?", "", text[new.end():])  # carries on in the new chat
            if started and rest.strip():
                self.handle_text(rest)
            return
        switch = SWITCH.match(text)
        name = self.trigger_re.sub("", switch.group("name")).strip() if switch else ""
        if name and len(name.split()) <= 8:
            switched = self.switch_chat(name)
            # Whatever came after the chat's name ("... and fix the header. Enter.") carries on there.
            rest = re.sub(r"^[\s.,!?]*(?:and\s+)?", "", text[switch.end():])
            if switched and rest.strip():
                self.handle_text(rest)
            return

        text = spoken_breaks(text)  # "new line" / "new paragraph"
        if self.trigger_re.search(text):
            rest = self.trigger_re.sub("", text).lstrip(" \t").rstrip()  # keep a "new line" at the start
            if rest and not all(w in FILLER for w in normalize(rest).split()):  # drop a lone "okay"
                self.chunks.append(rest)
            self.send_buffer()
        else:
            self.chunks.append(text)
            self.show_chunks()

    def press_stop(self, quiet=False):
        """Presses Claude's Stop button. True if Claude was working."""
        hwnd = find_claude_window()
        if hwnd and claude_ui.stop_claude(hwnd):
            self.read_job += 1  # don't read out a reply that was cut short
            beep("delete")
            self.set_last("Stopped Claude.")
            log("stopped Claude")
            return True
        if not quiet:
            self.set_last("Claude isn't working on anything right now.")
        return False

    def start_new_chat(self, project=""):
        """Opens a fresh chat, or a fresh chat in a project when one is named."""
        hwnd = find_claude_window()
        where, ok = "", False
        if hwnd and project:
            projects = claude_ui.list_projects(hwnd)
            folder, score = claude_ui.match_with_score(project, [(f, None) for f in projects])
            log(f"new chat in {project!r}: project {folder[0] if folder else None!r} ({score:.2f})")
            if folder and projects[folder[0]].get("new") is not None:
                ok, where = claude_ui.switch_to(projects[folder[0]]["new"]), f" in {folder[0]}"
            else:
                beep("error")
                self.set_last(f'Couldn\'t find a project called "{project}". '
                              "It has to be visible in Claude's sidebar.")
                return False
        elif hwnd:
            ok = claude_ui.new_chat(hwnd)
        if not ok:
            beep("error")
            self.set_last("Couldn't start a new chat.")
            return False
        beep("switch")
        unlocked = bool(self.pinned)
        if unlocked:  # a new chat can't be sent to while locked to another one
            self.set_pinned(None)
        self.current_title = None
        self.update_target_label()
        self.set_last(f"Started a new chat{where}." + (" Chat lock turned off." if unlocked else ""))
        self.last_speech_at = time.time()
        return True

    def send_buffer(self):
        """Sends everything said so far (the send word, or the Send now button)."""
        message = re.sub(r"[ \t]*\n[ \t]*", "\n", " ".join(self.chunks)).strip()
        # A capital letter after each line break, like at the start.
        message = re.sub(r"\n([a-z])", lambda m: "\n" + m.group(1).upper(), message)
        self.chunks = []
        self.show_chunks()
        if not message:
            self.set_last("Nothing to send yet.")
        elif not self.send(message[0].upper() + message[1:]):
            self.chunks = [message]  # not sent: keep it so nothing you said is lost
            self.show_chunks()
        if self.use_wake_word.get():
            self.awake = False

    def switch_chat(self, spoken_name):
        hwnd = find_claude_window()
        chats = claude_ui.list_chats(hwnd) if hwnd else []
        match, chat_score = claude_ui.match_with_score(spoken_name, chats)
        # A project folder ("my-website") can be named too: go to its newest chat.
        projects = claude_ui.list_projects(hwnd) if hwnd else {}
        folder, folder_score = claude_ui.match_with_score(spoken_name, [(f, None) for f in projects])
        log(f"switch to {spoken_name!r}: chat {match[0] if match else None!r} ({chat_score:.2f}), "
            f"project {folder[0] if folder else None!r} ({folder_score:.2f})")
        if folder and folder_score > chat_score:
            return self.go_to_project(hwnd, folder[0], projects[folder[0]])
        if not match:
            beep("error")
            self.set_last(f'Couldn\'t find a chat called "{spoken_name}". '
                                  "It has to be visible in Claude's sidebar.")
            return False
        title, button = match
        if claude_ui.switch_to(button) and claude_ui.wait_for_chat(hwnd, title):
            beep("switch")
            self.current_title = title
            if self.pinned:  # a locked chat follows a voice switch
                self.set_pinned(title)
            self.update_target_label()
            self.set_last("Switched to: " + title)
            self.last_speech_at = time.time()
            return True
        beep("error")
        self.set_last(f"Found {title!r} but couldn't open it.")
        return False

    def go_to_project(self, hwnd, folder, info):
        """Opens a project's newest chat; expands the folder first, or starts a chat if it has none."""
        if not info["chats"] and info.get("header") is not None:
            claude_ui.switch_to(info["header"])  # collapsed: open the folder
            time.sleep(0.6)
            info = claude_ui.list_projects(hwnd).get(folder, info)
        if info["chats"]:
            title = info["chats"][0]
            button = dict(claude_ui.list_chats(hwnd)).get(title)
            if button is not None and claude_ui.switch_to(button) and claude_ui.wait_for_chat(hwnd, title):
                beep("switch")
                self.current_title = title
                if self.pinned:
                    self.set_pinned(title)
                self.update_target_label()
                self.set_last(f"Switched to {folder}: {title}")
                self.last_speech_at = time.time()
                return True
        elif info.get("new") is not None and claude_ui.switch_to(info["new"]):
            beep("switch")
            self.set_last(f"Started a new chat in {folder}")
            self.last_speech_at = time.time()
            return True
        beep("error")
        self.set_last(f"Couldn't open the {folder} project.")
        return False

    # ---- "Talk to:" picker
    def load_settings(self):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def set_pinned(self, title):
        self.pinned = title
        self.settings["pinned_chat"] = title
        self.write_settings()
        self.update_target_label()

    def write_settings(self):
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2)
        except OSError:
            pass

    def update_target_label(self):
        if self.pinned:
            name, sub = self.pinned, "🔒  Locked to this chat  ·  click to change"
        else:
            name = self.current_title or "Whichever chat is open"
            sub = "Follows the chat on screen  ·  click to lock one"
        if len(name) > 38:
            name = name[:36] + "…"
        self.target_btn.configure(text=f"{name}   ▾")
        self.target_sub.configure(text=sub)

    def open_pinned_chat(self):
        """Make sure the locked chat is the one open in Claude. True when it is."""
        hwnd = find_claude_window()
        if not hwnd:
            return False
        if claude_ui.current_chat(hwnd) == self.pinned:
            return True
        button = dict(claude_ui.list_chats(hwnd)).get(self.pinned)
        return bool(button) and claude_ui.switch_to(button) and claude_ui.wait_for_chat(hwnd, self.pinned)

    def send(self, message):
        """Types the message into Claude and presses Enter. False when it couldn't."""
        if self.pinned and not self.open_pinned_chat():
            log(f"NOT sent, couldn't open locked chat {self.pinned!r}")
            beep("error")
            self.set_last(f'Not sent: couldn\'t find "{self.pinned}" in Claude\'s sidebar. '
                                  "Your text is kept.")
            return False
        # Switch to Claude first; never type into anything else.
        if not bring_claude_to_front() or not claude_in_front():
            log(f"NOT sent, couldn't bring Claude to front (front: {foreground_exe()!r})")
            self.set_last("Not sent: couldn't switch to the Claude window. Your text is kept.")
            return False
        claude_ui.focus_prompt(find_claude_window())  # make sure the cursor is in the message box
        sent_to = claude_ui.current_chat(find_claude_window())
        log(f"sending to {sent_to!r}: {message!r}")
        try:
            old_clip = self.root.clipboard_get()
        except tk.TclError:
            old_clip = None
        self.root.clipboard_clear()
        self.root.clipboard_append(message)
        self.root.update()
        paste_and_enter()
        beep("send")
        self.set_last("Sent: " + (message if len(message) < 120 else message[:117] + "..."))
        if self.read_replies.get():
            self.read_when_done(sent_to or self.current_title)

        def restore():
            self.root.clipboard_clear()
            if old_clip is not None:
                self.root.clipboard_append(old_clip)
        self.root.after(600, restore)
        return True

    # ---- background: model + microphone
    def load_model(self):
        from faster_whisper import WhisperModel
        bundled = os.path.join(RES_DIR, "models", MODEL_SIZE)
        if os.path.isfile(os.path.join(bundled, "model.bin")):
            source = bundled  # shipped with the installer: works fully offline
        else:
            source = MODEL_SIZE
            self.ui_queue.put(("status", "Loading speech model (first run downloads it)..."))
        self.model = WhisperModel(source, device="cpu", compute_type="int8")
        log(f"model loaded; mic: {sd.query_devices(kind='input')['name']}")
        threading.Thread(target=self.listen_safe, daemon=True).start()

    def listen_safe(self):
        try:
            self.listen()
        except Exception as exc:  # show mic errors instead of dying silently
            log(f"microphone error: {exc!r}")
            self.ui_queue.put(("status", "Microphone error - see log"))

    def listen(self):
        frame = int(SAMPLE_RATE * FRAME_MS / 1000)

        def callback(indata, frames, t, status):
            self.audio_queue.put(indata[:, 0].copy())

        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                            blocksize=frame, callback=callback):
            noise = 0.005
            pre_roll, speech, silent_frames, voiced_frames = [], [], 0, 0
            max_pre = int(PRE_ROLL_S * 1000 / FRAME_MS)
            end_after = int(SILENCE_TO_END_S * 1000 / FRAME_MS)
            max_frames = int(MAX_SEGMENT_S * 1000 / FRAME_MS)
            while True:
                chunk = self.audio_queue.get()
                if not self.mic_allowed():
                    # Claude isn't open (or isn't in front without the wake word): drop the audio.
                    pre_roll, speech, silent_frames, voiced_frames = [], [], 0, 0
                    continue
                rms = float(np.sqrt(np.mean(chunk ** 2)))
                threshold = max(0.006, noise * 3.0)
                loud = rms > threshold
                if not speech:
                    noise = 0.97 * noise + 0.03 * rms if not loud else noise
                    pre_roll.append(chunk)
                    pre_roll = pre_roll[-max_pre:]
                    if loud:
                        speech = pre_roll + []
                        pre_roll, silent_frames, voiced_frames = [], 0, 1
                    continue
                speech.append(chunk)
                if loud:
                    silent_frames = 0
                    voiced_frames += 1
                else:
                    silent_frames += 1
                if silent_frames >= end_after or len(speech) >= max_frames:
                    audio = np.concatenate(speech)
                    enough = voiced_frames * FRAME_MS / 1000 >= MIN_SPEECH_S
                    speech, silent_frames, voiced_frames = [], 0, 0
                    if enough:
                        text = self.transcribe(audio)
                        if text:
                            self.ui_queue.put(("text", text))

    def transcribe(self, audio):
        # hotwords nudges the model to hear these words instead of near-misses
        # ("into" for "Enter", "cloud" for "Claude", "delight" for "delete").
        segments, _ = self.model.transcribe(audio, language="en", beam_size=5,
                                            vad_filter=True, condition_on_previous_text=False,
                                            hotwords=self.hotwords)
        parts = [s.text.strip() for s in segments if s.no_speech_prob < 0.6]
        return " ".join(p for p in parts if p).strip()

    def run(self):
        self.root.mainloop()


def already_running() -> bool:
    """True when another copy of the app is open (only one may use the mic and keyboard)."""
    kernel32.CreateMutexW(None, False, "Handsoff.SingleInstance")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def carry_over_settings():
    """First run: keep the words and chat from before the app was called Handsoff."""
    if not FROZEN or os.path.exists(SETTINGS_PATH):
        return
    for old in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "TalkToClaude", "settings.json"),
                os.path.join(os.path.expanduser("~"), "TalkToClaude", "settings.json")):
        if os.path.exists(old):
            try:
                with open(old, encoding="utf-8") as src, open(SETTINGS_PATH, "w", encoding="utf-8") as dst:
                    dst.write(src.read())
                return
            except OSError:
                pass


if __name__ == "__main__":
    if already_running():
        user32.MessageBoxW(None, "Handsoff is already running.", "Handsoff", 0x40)
        sys.exit(0)
    carry_over_settings()
    App().run()

