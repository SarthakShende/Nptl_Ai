from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

NUMERIC_DIR_RE = re.compile(r"^\d{5,12}$")
LECTURE_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])(?:lec(?:ture)?|week|module)[\s_\-]*0*(\d{1,4})(?:[^a-z0-9]|$)"
)


@dataclass
class MetadataCandidate:
    course_id_candidate: Optional[str]
    course_title_candidate: Optional[str]
    lecture_number_candidate: Optional[int]
    metadata_status: str  # candidate | none


def extract_metadata(relative_path: str) -> MetadataCandidate:
    """Heuristic metadata extraction. Never confirms; only marks candidates."""
    parts = Path(relative_path).as_posix().split("/")
    # drop filename
    dirs = parts[:-1] if len(parts) > 1 else []
    filename = parts[-1] if parts else ""

    course_id = None
    course_title = None
    # find numeric course id in path
    for i, comp in enumerate(dirs):
        if NUMERIC_DIR_RE.match(comp):
            course_id = comp
            # next dir that is not numeric and not empty is a title candidate
            for j in range(i + 1, len(dirs)):
                cand = dirs[j].strip()
                if not cand:
                    continue
                if NUMERIC_DIR_RE.match(cand):
                    continue
                # avoid generic container names
                if cand.lower() in {"contents", "content", "nptel", "videos", "video", "pdf", "html"}:
                    continue
                course_title = cand
                break
            break

    lecture_num = None
    m = LECTURE_RE.search(filename)
    if m:
        try:
            lecture_num = int(m.group(1))
        except Exception:
            lecture_num = None
    else:
        # also check parent folder names for lecture hints
        for comp in reversed(dirs[-2:]):
            m2 = LECTURE_RE.search(comp)
            if m2:
                try:
                    lecture_num = int(m2.group(1))
                    break
                except Exception:
                    pass

    status = "candidate" if (course_id or course_title or lecture_num is not None) else "none"
    return MetadataCandidate(
        course_id_candidate=course_id,
        course_title_candidate=course_title,
        lecture_number_candidate=lecture_num,
        metadata_status=status,
    )
