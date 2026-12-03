"""
Dynamic session image registry for AODLF multimodal context management.
Decouples raw image binaries and OCR text from working-memory messages so switching
between text-only and vision-capable models preserves full image provenance.
"""

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class ImageArtifact:
    """Represents a dynamically tracked image attachment within a session."""
    image_id: str
    file_path: Path
    file_name: str
    base64_data: str
    text_density: float
    original_method: str  # "Vision" or "OCR"
    turn_index: int
    ocr_text: Optional[str] = None
    ocr_confidence: float = 0.0
    ocr_engine_name: Optional[str] = None
    promoted_to_vision: bool = False
    low_density_ocr_confirmed: bool = False
    vision_summary: Optional[str] = None

    @property
    def should_attach_for_vision(self) -> bool:
        """True if raw pixels should be sent when a vision-capable model is invoked."""
        return self.original_method == "Vision" or self.promoted_to_vision

    @property
    def is_ocr_only(self) -> bool:
        """True if this image currently uses OCR text unless promoted to vision."""
        return self.original_method == "OCR" and not self.promoted_to_vision

    @property
    def current_status(self) -> str:
        if self.promoted_to_vision:
            return "promoted_to_vision"
        if self.original_method == "Vision":
            return "vision_attached"
        return "ocr_only"

    @property
    def has_readable_ocr(self) -> bool:
        txt = (self.ocr_text or "").strip()
        return bool(
            txt
            and not txt.startswith("[OCR Engine:")
            and not txt.startswith("[Error")
            and txt != "[Empty OCR Text]"
        )


class ImageRegistry:
    """Manages session-level dynamic image artifacts, OCR caches, and promotions."""

    def __init__(self) -> None:
        self._artifacts: Dict[str, ImageArtifact] = {}
        self._path_to_id: Dict[str, str] = {}

    @staticmethod
    def make_image_id(file_path: Path) -> str:
        """Generates a deterministic short ID from resolved path, size, and mtime."""
        resolved = file_path.resolve()
        try:
            st = resolved.stat()
            sig = f"{resolved}|{st.st_size}|{st.st_mtime_ns}"
        except OSError:
            sig = str(resolved)
        digest = hashlib.sha256(sig.encode("utf-8", errors="replace")).hexdigest()
        return f"img_{digest[:12]}"

    def register(self, artifact: ImageArtifact) -> ImageArtifact:
        """Registers or refreshes an image artifact in the session registry."""
        resolved_key = str(artifact.file_path.resolve())
        existing_id = self._path_to_id.get(resolved_key)
        if existing_id and existing_id in self._artifacts:
            existing = self._artifacts[existing_id]
            if artifact.ocr_text and not existing.ocr_text:
                existing.ocr_text = artifact.ocr_text
                existing.ocr_confidence = artifact.ocr_confidence
                existing.ocr_engine_name = artifact.ocr_engine_name
            if artifact.low_density_ocr_confirmed:
                existing.low_density_ocr_confirmed = True
            if artifact.promoted_to_vision:
                existing.promoted_to_vision = True
            if artifact.vision_summary and not existing.vision_summary:
                existing.vision_summary = artifact.vision_summary
            return existing

        self._artifacts[artifact.image_id] = artifact
        self._path_to_id[resolved_key] = artifact.image_id
        return artifact

    def get(self, image_id: str) -> Optional[ImageArtifact]:
        return self._artifacts.get(image_id)

    def find_by_id_or_name(self, identifier: str) -> Optional[ImageArtifact]:
        """Resolves an artifact by exact image_id, filename, or filename stem."""
        clean = identifier.strip().strip("`\"'")
        if not clean:
            return None
        if clean in self._artifacts:
            return self._artifacts[clean]

        lower = clean.lower()
        for artifact in self._artifacts.values():
            if artifact.file_name.lower() == lower:
                return artifact
        for artifact in self._artifacts.values():
            if Path(artifact.file_name).stem.lower() == lower:
                return artifact
        return None

    def get_all(self) -> List[ImageArtifact]:
        return list(self._artifacts.values())

    def get_by_ids(self, image_ids: List[str]) -> List[ImageArtifact]:
        found: List[ImageArtifact] = []
        seen = set()
        for iid in image_ids:
            if iid in seen:
                continue
            art = self._artifacts.get(iid)
            if art is not None:
                found.append(art)
                seen.add(iid)
        return found

    def get_ocr_only_images(self, image_ids: Optional[List[str]] = None) -> List[ImageArtifact]:
        pool = self.get_by_ids(image_ids) if image_ids is not None else self.get_all()
        return [a for a in pool if a.is_ocr_only]

    def promote_to_vision(self, identifier: str) -> Optional[ImageArtifact]:
        """Upgrades an OCR-only image artifact to attach raw pixels for vision models."""
        artifact = self.find_by_id_or_name(identifier)
        if artifact is None:
            return None
        artifact.promoted_to_vision = True
        return artifact

    def update_ocr(
        self,
        image_id: str,
        ocr_text: str,
        confidence: float,
        engine_name: Optional[str],
        confirmed: bool = True,
    ) -> None:
        artifact = self._artifacts.get(image_id)
        if artifact is None:
            return
        artifact.ocr_text = ocr_text
        artifact.ocr_confidence = confidence
        artifact.ocr_engine_name = engine_name
        if confirmed:
            artifact.low_density_ocr_confirmed = True

    def set_vision_summary(self, image_id: str, summary: str) -> None:
        artifact = self._artifacts.get(image_id)
        if artifact is not None and summary.strip():
            artifact.vision_summary = summary.strip()

    def clear(self) -> None:
        self._artifacts.clear()
        self._path_to_id.clear()
