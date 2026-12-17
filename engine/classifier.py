from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_CATEGORIES: Dict[str, List[str]] = {
    "video": [".mp4", ".flv", ".avi", ".mkv", ".mov", ".wmv", ".webm"],
    "audio": [".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"],
    "pdf": [".pdf"],
    "html": [".html", ".htm"],
    "document": [".doc", ".docx", ".odt", ".rtf"],
    "presentation": [".ppt", ".pptx", ".odp"],
    "text_technical": [".txt", ".tex", ".md", ".xml", ".csv", ".json"],
    "image": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".svg"],
}


def build_extension_map(categories: Optional[Dict[str, List[str]]] = None) -> Dict[str, str]:
    src = categories or DEFAULT_CATEGORIES
    mapping: Dict[str, str] = {}
    for category, exts in src.items():
        for ext in exts:
            e = ext.lower()
            if not e.startswith("."):
                e = "." + e
            mapping[e] = category
    return mapping


class FileClassifier:
    def __init__(self, categories: Optional[Dict[str, List[str]]] = None):
        self.categories = categories or DEFAULT_CATEGORIES
        self.ext_map = build_extension_map(self.categories)

    def classify(self, filename: str) -> str:
        ext = Path(filename).suffix.lower()
        return self.ext_map.get(ext, "other")

    def normalize_extension(self, filename: str) -> str:
        return Path(filename).suffix.lower()
