"""
Media Router for Multimodal Decision Logic (OCR vs Vision).
Calculates text density ratio and performs semantic prompt analysis to decide
between lightweight OCR or a full Multimodal Vision model.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple
from PIL import Image, ImageFilter, ImageStat

from server.config.settings import TEXT_DENSITY_OCR_THRESHOLD
from server.multimodal.ocr_engine import OCREngine


@dataclass
class MediaRoutingResult:
    method: str  # "OCR" or "Vision"
    text_density: float
    confidence: float
    reason: str
    extracted_text: Optional[str] = None
    needs_vision_model: bool = False
    engine_name: Optional[str] = None


class MediaRouter:
    """Decides whether an uploaded image should be preprocessed via OCR or sent directly to a Vision model."""

    OCR_PROMPT_KEYWORDS = {
        "read", "transcribe", "ocr", "extract text", "what does it say",
        "copy the text", "document", "receipt", "invoice", "article",
        "paper", "text in image", "code in screenshot", "words"
    }

    EXPLICIT_VISION_OVERRIDE_PHRASES = {
        "use vision", "using vision", "with vision", "via vision",
        "switch to vision", "vision model", "visually inspect",
        "visual inspection", "raw image", "raw pixels", "look at the pixels",
        "use the vision", "call vision", "send to vision", "route to vision",
    }

    VISION_PROMPT_KEYWORDS = {
        "what is in", "describe", "identify", "color", "colors", "drawing",
        "diagram", "chart", "graph", "plot", "picture of", "scene",
        "where is", "how many", "look like", "visualize", "style", "facial",
        "detect", "explain the flow", "architecture diagram", "ui design",
        "vision", "visual", "visually", "appearance", "looks like",
        "depict", "depicted", "depicting", "illustrated", "illustration",
        "graphic", "graphics", "artwork", "photograph", "photo", "sketch",
        "meme", "portrait", "landscape", "thumbnail", "screenshot", "infographic",
        "bar chart", "pie chart", "line graph", "scatter plot", "histogram",
        "flowchart", "flow chart", "wireframe", "mockup", "schematic",
        "blueprint", "topology", "mind map", "venn diagram", "heatmap",
        "circuit", "floor plan", "table layout",
        "read the chart", "read the graph", "read the diagram",
        "explain the chart", "explain the diagram", "explain the graph",
        "explain the figure", "explain the screenshot",
        "layout", "alignment", "icon", "icons", "logo", "logos",
        "symbol", "symbols", "shape", "shapes", "arrow", "arrows",
        "pointing", "circled", "highlighted", "annotated", "annotation",
        "bounding box", "foreground", "background",
        "top left", "top right", "bottom left", "bottom right",
        "left side", "right side", "upper left", "upper right",
        "lower left", "lower right", "cropped", "blurry", "pixelated", "zoom in",
        "handwritten", "handwriting",
        "objects in the", "person in the", "people in the", "faces in the",
        "facial expression", "wearing", "lighting", "texture",
        "visual pattern", "color contrast", "font color", "color scheme", "palette",
        "what the image is", "what is the image", "what is this image",
        "what is that image", "what kind of image", "what type of image",
        "what is this picture", "what the picture is", "what is this photo",
        "what the photo is", "what is this screenshot", "what the screenshot is",
        "what is shown", "what is depicted", "what is drawn",
        "what's in", "whats in", "what's on", "whats on",
        "what's shown", "whats shown", "what do you see",
        "can you see", "do you see", "tell me what you see",
    }

    VISUAL_FOLLOWUP_PHRASES = {
        "in the image", "in the picture", "in the diagram", "in the photo",
        "in this screenshot", "in the chart", "look at the image", "look closely",
        "inspect the image", "re-examine", "check the diagram", "what does it show",
        "what colors", "visual detail",
        "describe the image", "describe this image", "describe that image",
        "describe the picture", "describe the photo", "describe the screenshot",
        "explain the image", "explain this image", "analyze the image", "analyse the image",
        "inspect the picture", "inspect the photo", "inspect the screenshot",
        "look at the picture", "look at the photo", "look at the screenshot",
        "look at the diagram", "look at the chart", "look at it",
        "view the image", "check the image", "check the screenshot", "examine the image",
        "see the image", "see the picture", "see the diagram", "see the screenshot",
        "in the screenshot", "in the figure", "in the graph",
        "on the screen", "on the image",
        "from the picture", "from the photo", "from the screenshot",
        "tell me what the image", "tell me about the image",
        "what does the image", "what does this image", "what does the picture",
        "what does the diagram", "what does the chart", "what does the graph",
        "what does the screenshot",
    }

    def __init__(self, ocr_engine: Optional[OCREngine] = None):
        self.ocr_engine = ocr_engine or OCREngine()

    @classmethod
    def prompt_needs_visual_inspection(cls, prompt: str) -> bool:
        """Returns True when prompt language indicates visual inspection rather than plain text/OCR."""
        prompt_clean = (prompt or "").lower()
        if any(phrase in prompt_clean for phrase in cls.EXPLICIT_VISION_OVERRIDE_PHRASES):
            return True
        ocr_kw_count = sum(1 for kw in cls.OCR_PROMPT_KEYWORDS if kw in prompt_clean)
        vision_kw_count = sum(
            1 for kw in (cls.VISION_PROMPT_KEYWORDS | cls.VISUAL_FOLLOWUP_PHRASES) if kw in prompt_clean
        )
        return vision_kw_count > ocr_kw_count

    async def extract_ocr_for_image(self, image_path: Path) -> Tuple[str, float, Optional[str]]:
        """Runs the OCR engine hierarchy and normalizes the engine name."""
        extracted_text, conf, engine_name = await self.ocr_engine.extract_text(image_path)
        return extracted_text, conf, (engine_name if engine_name != "None" else None)

    def estimate_text_density(self, image_path: Path) -> float:
        """
        Estimates the ratio of high-contrast text/edge regions to total image area.
        Returns a float between 0.0 (pure visual/gradient) and 1.0 (dense text document).
        """
        try:
            with Image.open(image_path) as img:
                # Convert to grayscale
                gray = img.convert("L")
                w, h = gray.size
                if w == 0 or h == 0:
                    return 0.0

                # Edge detection filter
                edges = gray.filter(ImageFilter.FIND_EDGES)
                # Binarize edges
                threshold = 50
                bin_edges = edges.point(lambda p: 255 if p > threshold else 0)

                stat = ImageStat.Stat(bin_edges)
                edge_pixel_ratio = (stat.mean[0] / 255.0)

                # Scaling factor: documents typically have 0.05 - 0.25 raw edge density
                # which maps to high text density (0.4 - 0.9)
                density = min(1.0, edge_pixel_ratio * 3.5)
                return round(density, 3)
        except Exception:
            return 0.20

    async def decide_route(
        self,
        image_path: Path,
        user_prompt: str,
        has_vision_model: bool = True
    ) -> MediaRoutingResult:
        """
        Evaluates true image text density and user prompt to choose between OCR or Vision pipeline.
        """
        prompt_clean = user_prompt.lower()
        density = self.estimate_text_density(image_path)

        # If no vision model is configured in the session, only auto-OCR high-density images;
        # low-density images still report Vision requirement so the safeguard warns the user.
        if not has_vision_model:
            if density >= TEXT_DENSITY_OCR_THRESHOLD:
                extracted_text, conf, engine_name = await self.extract_ocr_for_image(image_path)
                return MediaRoutingResult(
                    method="OCR",
                    text_density=density,
                    confidence=conf,
                    reason=(
                        f"High text density ({density:.1%}) with no vision model configured -> OCR Path."
                    ),
                    extracted_text=extracted_text,
                    needs_vision_model=False,
                    engine_name=engine_name,
                )
            return MediaRoutingResult(
                method="Vision",
                text_density=density,
                confidence=0.85,
                reason=(
                    f"Low text density ({density:.1%}) detected; visual content requires vision model "
                    "or explicit OCR confirmation."
                ),
                needs_vision_model=True,
            )

        if any(phrase in prompt_clean for phrase in self.EXPLICIT_VISION_OVERRIDE_PHRASES):
            return MediaRoutingResult(
                method="Vision",
                text_density=density,
                confidence=0.98,
                reason="Explicit vision request detected -> Multimodal Vision Path.",
                needs_vision_model=True,
            )

        # Semantic Analysis on prompt
        ocr_kw_count = sum(1 for kw in self.OCR_PROMPT_KEYWORDS if kw in prompt_clean)
        vision_kw_count = sum(
            1 for kw in (self.VISION_PROMPT_KEYWORDS | self.VISUAL_FOLLOWUP_PHRASES)
            if kw in prompt_clean
        )

        # High Text Density with text-oriented prompt -> OCR Path
        if density >= TEXT_DENSITY_OCR_THRESHOLD and ocr_kw_count >= vision_kw_count:
            extracted_text, conf, engine_name = await self.extract_ocr_for_image(image_path)
            return MediaRoutingResult(
                method="OCR",
                text_density=density,
                confidence=conf,
                reason=f"High text density ({density:.1%}) & document inquiry -> Efficient OCR Path.",
                extracted_text=extracted_text,
                needs_vision_model=False,
                engine_name=engine_name,
            )

        # Explicit vision question
        if vision_kw_count > ocr_kw_count:
            return MediaRoutingResult(
                method="Vision",
                text_density=density,
                confidence=0.92,
                reason=f"Visual / diagram inquiry detected -> Multimodal Vision Path.",
                needs_vision_model=True
            )

        # Low density (< TEXT_DENSITY_OCR_THRESHOLD, default 15%)
        if density < TEXT_DENSITY_OCR_THRESHOLD:
            return MediaRoutingResult(
                method="Vision",
                text_density=density,
                confidence=0.85,
                reason=f"Low text density ({density:.1%}) -> Multimodal Vision Path.",
                needs_vision_model=True
            )

        # Indecisive / low probability score -> Default to Vision model if available
        return MediaRoutingResult(
            method="Vision",
            text_density=density,
            confidence=0.60,
            reason="Ambiguous image modality; defaulting to Multimodal Vision model for maximum accuracy.",
            needs_vision_model=True
        )
