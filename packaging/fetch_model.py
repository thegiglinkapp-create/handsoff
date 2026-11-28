"""Downloads the Whisper speech model into models/base.en so the packaged app works offline.

Run once before building:  python packaging/fetch_model.py
(Running the app from source doesn't need this: it downloads the model on first start.)
"""
import os

from faster_whisper.utils import download_model

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
target = os.path.join(ROOT, "models", "base.en")
os.makedirs(target, exist_ok=True)
download_model("base.en", output_dir=target)
print("Model saved to", target)
