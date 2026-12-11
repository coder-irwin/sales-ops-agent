"""Parse sales_playbook.txt into numbered sections."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_HEADING = re.compile(r"^(\d{2})\.\s+(.+?)\s*$")


@dataclass(frozen=True)
class Section:
    number: str  # "01".."08"
    title: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"section": self.number, "title": self.title, "text": self.text}


class Playbook:
    def __init__(self, path: Path):
        self.sections: dict[str, Section] = {}
        current: tuple[str, str] | None = None
        body: list[str] = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            m = _HEADING.match(line.strip())
            if m:
                if current:
                    self._add(current, body)
                current, body = (m.group(1), m.group(2).title()), []
            elif current:
                body.append(line.strip())
        if current:
            self._add(current, body)

    def _add(self, head: tuple[str, str], body: list[str]) -> None:
        number, title = head
        self.sections[number] = Section(number, title, " ".join(b for b in body if b))

    @staticmethod
    def normalise(number: str | int) -> str:
        return f"{int(str(number).strip().lstrip('§') or 0):02d}"

    def get(self, number: str | int) -> Section | None:
        try:
            return self.sections.get(self.normalise(number))
        except ValueError:
            return None

    def search(self, query: str, limit: int = 3) -> list[Section]:
        words = {w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 3}
        scored = []
        for s in self.sections.values():
            hay = f"{s.title} {s.text}".lower()
            score = sum(hay.count(w) for w in words)
            if score:
                scored.append((score, s.number, s))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [s for _, _, s in scored[:limit]]
