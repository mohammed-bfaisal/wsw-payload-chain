"""The payload computer's own memory card (challenge step 3): a directory that survives a payload restart.

    <dir>/images/IMG_00001.png         the image as captured
    <dir>/images/IMG_00001.json        sidecar: ADCS at exposure, exposure time, sha256, camera meta, source
    <dir>/outbox.json                  images still to be downlinked (resume after a crash)
    <dir>/counter.json                 next image id
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class SdCard:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.images = self.root / "images"
        self.images.mkdir(parents=True, exist_ok=True)

    def _read(self, name: str, default: Any) -> Any:
        p = self.root / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    def _write(self, name: str, obj: Any) -> None:
        p = self.root / name
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
        tmp.replace(p)

    def next_id(self) -> int:
        n = int(self._read("counter.json", {"next": 1})["next"])
        self._write("counter.json", {"next": n + 1})
        return n

    def save(self, image_id: int, data: bytes, ext: str, sidecar: dict[str, Any]) -> Path:
        stem = f"IMG_{image_id:05d}"
        p = self.images / f"{stem}.{ext}"
        p.write_bytes(data)
        side = {**sidecar, "image_id": image_id, "file": p.name, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest()}
        (self.images / f"{stem}.json").write_text(json.dumps(side, indent=1), encoding="utf-8")
        return p

    def load(self, image_id: int) -> tuple[bytes, dict[str, Any]]:
        side = json.loads((self.images / f"IMG_{image_id:05d}.json").read_text(encoding="utf-8"))
        data = (self.images / side["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != side["sha256"]:
            raise OSError(f"image {image_id}: stored file does not match its sha256 (card corrupted)")
        return data, side

    def outbox(self) -> list[int]:
        return [int(x) for x in self._read("outbox.json", [])]

    def queue(self, image_id: int) -> None:
        ob = self.outbox()
        if image_id not in ob:
            ob.append(image_id)
            self._write("outbox.json", ob)

    def mark_sent(self, image_id: int) -> None:
        self._write("outbox.json", [i for i in self.outbox() if i != image_id])
