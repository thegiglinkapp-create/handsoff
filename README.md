<p align="center">
  <img src="talk_to_claude.png" width="96" alt="Handsoff icon">
</p>

<h1 align="center">Handsoff</h1>

<p align="center">
  Talk to Claude without touching your keyboard.<br>
  Free · 100% offline · Windows
</p>

<p align="center">
  <a href="../../releases/latest"><b>Download for Windows</b></a> ·
  <a href="https://millzy97.itch.io/handsoff">itch.io page</a> ·
  <a href="https://tally.so/r/o9GdAb">Send feedback</a>
</p>

---

Handsoff is a small Windows app for the **Claude desktop app**. Say a wake word, talk normally, finish with "enter", and your message is typed into Claude and sent for you. No keyboard, no mouse.

<p align="center">
  <img src="docs/screenshot-1-main.png" width="380" alt="Handsoff main window">
</p>

## How it works

1. Open the Claude desktop app and start Handsoff.
2. Say **"Hey Claude"**. You'll hear a soft chime.
3. Talk normally. Pauses are fine.
4. Finish with **"enter"** and it's sent.

## Features

- **Wake word + send word.** Nothing happens until you say "Hey Claude", and nothing is sent until "enter" is the last word you say. Change both in settings.
- **Hear the reply.** Say "Hey Claude, read that" and Claude reads its latest reply out loud. Or turn on "Read replies aloud" in settings and every reply is read as soon as Claude finishes. Say "stop" to stop.
- **Switch chats by voice.** "Switch to my website project" or "let's go to the budget tracker" opens that chat or project in Claude.
- **Start new chats.** "New chat" opens a fresh chat; "new chat in my website project" starts one in a project.
- **Get around by voice.** "Scroll up", "scroll down", "go to the bottom". "Stop Claude" stops a reply that's going the wrong way.
- **Line breaks.** Say "new line" or "new paragraph" to lay out longer messages.
- **Lock one chat.** Pick a chat and everything you say goes there.
- **Fix mistakes by voice.** "delete that", "clear all", "cancel".
- **Only types into Claude.** It never types into Discord, your browser or anything else, and it only listens while Claude is open.
- **Minimize to the taskbar** and it keeps listening.
- **100% offline speech recognition.** Whisper runs on your own PC. Nothing you say leaves your computer, except the messages you choose to send to Claude.

| Pick a chat | Built-in guide | Settings |
|---|---|---|
| <img src="docs/screenshot-2-chats.png" width="260"> | <img src="docs/screenshot-3-guide.png" width="260"> | <img src="docs/screenshot-4-settings.png" width="260"> |

## Voice commands

| Say | What it does |
|---|---|
| "Hey Claude" | Start listening |
| "... enter" | Send the message (only as the last word) |
| "switch to *chat name*" | Open that chat or project |
| "new chat" / "new chat in *project*" | Start a fresh chat |
| "new line" / "new paragraph" | Line break in your message |
| "delete that" | Remove the last bit you said |
| "clear all" | Remove everything so far |
| "cancel" | Clear everything and stop listening |
| "read that" | Read Claude's latest reply out loud |
| "stop" | Stop reading |
| "stop Claude" | Stop Claude while it's working |
| "scroll up" / "scroll down" / "go to the bottom" | Move through the chat |
| "stop listening" / "start listening" | Pause / resume |

## Install

1. Download `Handsoff-Setup-x.x.x.exe` from [Releases](../../releases/latest).
2. Run it. Windows may say **"Windows protected your PC"** because the app isn't code-signed yet. Click **More info → Run anyway**.
3. No admin rights needed. Uninstall any time from Windows Settings → Apps.

**Requirements:** Windows 10 or 11 (64-bit), the Claude desktop app, and a microphone (a headset works best).

## Run from source

Python 3.11 is recommended.

```powershell
git clone https://github.com/<your-username>/handsoff.git
cd handsoff
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python talk_to_claude.py
```

The speech model (~140 MB) downloads automatically the first time.

## Build the installer

```powershell
pip install pyinstaller
python packaging\fetch_model.py
cd packaging
pyinstaller Handsoff.spec
ISCC.exe installer.iss
```

`ISCC.exe` comes with [Inno Setup 6](https://jrsoftware.org/isinfo.php). The installer lands in `packaging\output\`.

## How it's built

- **Speech:** [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (`base.en`, int8, on the CPU), with the wake word, send word and your chat names fed in as hints so they're recognised reliably.
- **Talking to Claude:** Windows UI Automation reads Claude's sidebar to find and switch chats, then the message is pasted into Claude's message box and sent.
- **Reading replies:** Handsoff waits until Claude's Stop button disappears, then presses the Claude app's own Read aloud button on the newest reply. While Claude is speaking, Handsoff ignores everything except "stop" and the wake word, so it doesn't transcribe Claude's voice.
- **UI:** [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter).

Built with a lot of help from Claude itself.

## Support

Handsoff is free. If it saves you some typing, a coffee is always appreciated: [buymeacoffee.com/millzy97](https://buymeacoffee.com/millzy97)

Found a bug or have an idea? Use the **Feedback** button in the app, or open an issue here.

---

*Handsoff is an independent project and is not affiliated with or endorsed by Anthropic. Claude is a trademark of Anthropic.*
