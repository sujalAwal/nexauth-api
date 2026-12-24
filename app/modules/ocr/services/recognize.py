"""Recognition layer — bytes in, page artifact out.

Two engines, deliberately separated from extraction:

* **PDF text layer** (PyMuPDF): digital PDFs (HIS-generated bills) give exact
  text *and* exact bounding boxes with zero OCR error and ~50ms latency. This
  should handle most of the corpus, so it runs first.
* **OCR** (PaddleOCR -> RapidOCR -> Tesseract): only for scans and photos.

The output ``PageArtifact`` is the single intermediate representation every
later layer consumes. It is persisted with the result so ``/reprocess`` can
re-extract without paying for OCR again.
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import httpx
import numpy as np

from app.core.config import settings

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF"
IMAGE_MAGIC = (
    b"\x89PNG",
    b"\xff\xd8\xff",  # jpeg
    b"II*\x00",
    b"MM\x00*",  # tiff
    b"BM",  # bmp
    b"GIF8",
)


# ---------------------------------------------------------------------------
# Artifact model
# ---------------------------------------------------------------------------

@dataclass
class Token:
    """One recognized text box, normalised to [x0, y0, x1, y1]."""

    text: str
    bbox: list[float]
    conf: float
    source: str = "ocr"  # "pdf" | "ocr"

    @property
    def x_center(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def y_center(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.bbox[3] - self.bbox[1])

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "bbox": [round(v, 1) for v in self.bbox],
            "conf": round(float(self.conf), 4),
            "source": self.source,
        }


@dataclass
class PageArtifact:
    page_no: int
    width: float
    height: float
    tokens: list[Token] = field(default_factory=list)
    source: str = "ocr"  # "pdf_text" | "ocr"
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_no": self.page_no,
            "width": round(self.width, 1),
            "height": round(self.height, 1),
            "source": self.source,
            "text": self.text,
            "tokens": [t.to_dict() for t in self.tokens],
        }


@dataclass
class RecognitionResult:
    pages: list[PageArtifact]
    engine: str
    elapsed_ms: dict[str, float]
    page_count: int
    truncated: bool = False

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)

    @property
    def tokens(self) -> list[Token]:
        out: list[Token] = []
        for page in self.pages:
            out.extend(page.tokens)
        return out

    @property
    def confidence(self) -> float:
        values = [t.conf for t in self.tokens if t.text.strip()]
        return sum(values) / len(values) if values else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "page_count": self.page_count,
            "truncated": self.truncated,
            "elapsed_ms": {k: round(v, 1) for k, v in self.elapsed_ms.items()},
            "pages": [p.to_dict() for p in self.pages],
        }

    # -- persistence helpers ------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecognitionResult":
        pages = [
            PageArtifact(
                page_no=p.get("page_no", 0),
                width=float(p.get("width") or 0),
                height=float(p.get("height") or 0),
                source=p.get("source", "ocr"),
                text=p.get("text", ""),
                tokens=[
                    Token(
                        text=t.get("text", ""),
                        bbox=[float(v) for v in t.get("bbox", [0, 0, 0, 0])],
                        conf=float(t.get("conf") or 0.0),
                        source=t.get("source", "ocr"),
                    )
                    for t in p.get("tokens", [])
                ],
            )
            for p in data.get("pages", [])
        ]
        return cls(
            pages=pages,
            engine=data.get("engine", "unknown"),
            elapsed_ms=data.get("elapsed_ms", {}) or {},
            page_count=data.get("page_count", len(pages)),
            truncated=bool(data.get("truncated", False)),
        )


# ---------------------------------------------------------------------------
# Line reconstruction
# ---------------------------------------------------------------------------

def build_lines(tokens: list[Token]) -> list[list[Token]]:
    """Group tokens into visual lines (top-to-bottom, left-to-right).

    This is why extraction no longer regexes a single joined string: line
    boundaries are preserved, so ``label: value`` stays on one line.
    """
    usable = [t for t in tokens if t.text and t.text.strip()]
    if not usable:
        return []

    usable.sort(key=lambda t: (t.y_center, t.bbox[0]))
    median_h = float(np.median([t.height for t in usable])) or 10.0
    tolerance = max(4.0, median_h * 0.6)

    lines: list[list[Token]] = []
    current: list[Token] = [usable[0]]
    baseline = usable[0].y_center

    for token in usable[1:]:
        if abs(token.y_center - baseline) <= tolerance:
            current.append(token)
            baseline = (baseline * (len(current) - 1) + token.y_center) / len(current)
        else:
            lines.append(sorted(current, key=lambda t: t.bbox[0]))
            current = [token]
            baseline = token.y_center
    lines.append(sorted(current, key=lambda t: t.bbox[0]))
    return lines


def lines_to_text(lines: list[list[Token]]) -> str:
    out: list[str] = []
    for line in lines:
        parts: list[str] = []
        prev = None
        for token in line:
            if prev is not None and token.bbox[0] - prev.bbox[2] > token.height * 0.8:
                parts.append("  ")  # visual gap -> column separator
            parts.append(token.text.strip())
            prev = token
        out.append(" ".join(parts).strip())
    return "\n".join(out)


# ---------------------------------------------------------------------------
# File type detection
# ---------------------------------------------------------------------------

def sniff_kind(data: bytes) -> str | None:
    """Return 'pdf', 'image' or None based on magic bytes (not extension)."""
    if not data:
        return None
    head = data[:16]
    if head.startswith(PDF_MAGIC):
        return "pdf"
    if any(head.startswith(sig) for sig in IMAGE_MAGIC):
        return "image"
    # WebP: RIFF....WEBP
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    return None


# ---------------------------------------------------------------------------
# OCR engines (lazy singletons — model load is expensive)
# ---------------------------------------------------------------------------

_engine_lock = threading.Lock()
_engines: dict[str, Any] = {}


def _detect_paddle_major(module: Any) -> int:
    version = getattr(module, "__version__", "2")
    try:
        return int(str(version).split(".")[0])
    except (ValueError, IndexError):
        return 2


def _get_paddle() -> Any:
    if "paddle" in _engines:
        return _engines["paddle"]
    with _engine_lock:
        if "paddle" in _engines:
            return _engines["paddle"]
        import paddleocr

        major = _detect_paddle_major(paddleocr)
        if major >= 3:
            engine = paddleocr.PaddleOCR(lang=settings.OCR_LANG, use_textline_orientation=True)
        else:  # 2.x
            engine = paddleocr.PaddleOCR(
                use_angle_cls=True, lang=settings.OCR_LANG, show_log=False, use_gpu=False
            )
        _engines["paddle"] = (engine, major)
        logger.info("PaddleOCR %s initialized (lang=%s)", major, settings.OCR_LANG)
        return _engines["paddle"]


def _get_rapidocr() -> Any:
    if "rapid" in _engines:
        return _engines["rapid"]
    with _engine_lock:
        if "rapid" in _engines:
            return _engines["rapid"]
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        _engines["rapid"] = engine
        logger.info("RapidOCR (ONNX) initialized")
        return engine


def _quad_to_bbox(points: Any) -> list[float]:
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    return [
        float(pts[:, 0].min()),
        float(pts[:, 1].min()),
        float(pts[:, 0].max()),
        float(pts[:, 1].max()),
    ]


def _run_paddle(img: np.ndarray) -> list[Token]:
    engine, major = _get_paddle()
    tokens: list[Token] = []
    if major >= 3:
        result = engine.predict(img)
        if not result:
            return tokens
        page = result[0]
        payload = getattr(page, "json", None) or page
        res = payload.get("res", payload) if isinstance(payload, dict) else {}
        texts = res.get("rec_texts") or []
        scores = res.get("rec_scores") or []
        polys = res.get("rec_polys") or res.get("dt_polys") or []
        for text, score, poly in zip(texts, scores, polys):
            if not str(text).strip():
                continue
            tokens.append(Token(str(text), _quad_to_bbox(poly), float(score), "ocr"))
        return tokens

    result = engine.ocr(img, cls=True)
    if not result or not result[0]:
        return tokens
    for line in result[0]:
        box, (text, score) = line[0], line[1]
        if not str(text).strip():
            continue
        tokens.append(Token(str(text), _quad_to_bbox(box), float(score), "ocr"))
    return tokens


def _run_rapidocr(img: np.ndarray) -> list[Token]:
    engine = _get_rapidocr()
    result, _elapsed = engine(img)
    tokens: list[Token] = []
    for box, text, score in result or []:
        if not str(text).strip():
            continue
        tokens.append(Token(str(text), _quad_to_bbox(box), float(score), "ocr"))
    return tokens


def _run_tesseract(img: np.ndarray) -> list[Token]:
    import pytesseract
    from PIL import Image

    data = pytesseract.image_to_data(
        Image.fromarray(img), lang=settings.OCR_LANG, output_type=pytesseract.Output_DICT
    )
    tokens: list[Token] = []
    for i, text in enumerate(data.get("text", [])):
        if not str(text).strip():
            continue
        left, top = data["left"][i], data["top"][i]
        w, h = data["width"][i], data["height"][i]
        tokens.append(
            Token(str(text), [left, top, left + w, top + h], float(data["confidence"][i]) / 100.0, "ocr")
        )
    return tokens


def _get_remote_client() -> httpx.Client:
    """Build the synchronous HTTP client used by the remote OCR adapter."""
    base_url = settings.OCR_REMOTE_URL.strip().rstrip("/")
    token = settings.OCR_REMOTE_TOKEN.strip()
    if not base_url:
        raise ValueError("OCR_REMOTE_URL must be set when OCR_ENGINE=remote")
    if not token:
        raise ValueError("OCR_REMOTE_TOKEN must be set when OCR_ENGINE=remote")

    return httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(settings.OCR_REMOTE_TIMEOUT_SECONDS),
        follow_redirects=True,
    )


def _run_remote(img: np.ndarray) -> list[Token]:
    """Send one image to the remote OCR service and normalize its tokens.

    The service contract uses pixel-space ``bbox`` values in the coordinate
    system of the submitted image, matching the local OCR engine adapters.
    """
    ok, encoded = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("Unable to encode image for remote OCR")

    with _get_remote_client() as client:
        response = client.post(
            "/v1/extract",
            files={"file": ("page.png", encoded.tobytes(), "image/png")},
                        data={
                                "lang": settings.OCR_LANG,
                                "fields": json.dumps(
                                        {
                                                "document_type": "string or null",
                                                "facility": {
                                                        "name": "string or null",
                                                        "address": "string or null",
                                                        "phone": "string or null",
                                                        "pan_vat_registration": "string or null",
                                                        "other_header_text": "string or null",
                                                },
                                                "bill": {
                                                        "number": "string or null",
                                                        "date": "string as written or null",
                                                        "date_bs": "string or null",
                                                        "time": "string or null",
                                                        "encounter_or_patient_id": "string or null",
                                                        "claim_or_insurance_ref": "string or null",
                                                        "payment_mode": "string or null",
                                                },
                                                "patient": {
                                                        "name": "string or null",
                                                        "age": "string or null",
                                                        "sex": "string or null",
                                                        "age_sex_combined": "string or null",
                                                        "address": "string or null",
                                                        "contact": "string or null",
                                                        "other_ids": "string or null",
                                                },
                                                "line_items": [
                                                        {
                                                                "sno": "string or null",
                                                                "description": "string as written",
                                                                "quantity": "string or null",
                                                                "rate": "string or null",
                                                                "amount": "string or null",
                                                        }
                                                ],
                                                "financials": {
                                                        "subtotal": "string or null",
                                                        "discount": "string or null",
                                                        "vat_tax": "string or null",
                                                        "grand_total": "string or null",
                                                        "amount_in_words": "string or null",
                                                        "balance": "string or null",
                                                },
                                                "handwritten_or_extra_text": "string or null",
                                                "raw_notes": "any additional observations without inventing data",
                                        }
                                ),
                        },
        )
        logger.info(
            "Remote OCR response received: status=%d elapsed_ms=%.1f response_bytes=%d",
            response.status_code,
            response.elapsed.total_seconds() * 1000,
            len(response.content),
        )
        response.raise_for_status()
        payload = response.json()

    if not isinstance(payload, dict) or not isinstance(payload.get("tokens"), list):
        logger.warning(
            "Remote OCR returned an invalid response: status=%d response_type=%s",
            response.status_code,
            type(payload).__name__,
        )
        raise ValueError("Remote OCR response must contain a 'tokens' list")

    logger.debug("Remote OCR response parsed: token_count=%d", len(payload["tokens"]))
    tokens: list[Token] = []
    for item in payload["tokens"]:
        if not isinstance(item, dict):
            raise ValueError("Remote OCR token entries must be objects")
        text = str(item.get("text", ""))
        bbox = item.get("bbox")
        if not text.strip() or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        tokens.append(
            Token(
                text=text,
                bbox=[float(value) for value in bbox],
                conf=float(item.get("conf", 0.0)),
                source="ocr",
            )
        )
    return tokens


def _ocr_image(img: np.ndarray) -> tuple[list[Token], str]:
    """Try engines in order; return tokens + engine name that produced them."""
    order = ["paddle", "rapidocr", "tesseract"]
    forced = (settings.OCR_ENGINE or "auto").strip().lower()
    if forced != "auto":
        order = [forced]

    errors: list[str] = []
    for name in order:
        try:
            if name == "remote":
                tokens = _run_remote(img)
            elif name == "paddle":
                tokens = _run_paddle(img)
            elif name == "rapidocr":
                tokens = _run_rapidocr(img)
            elif name == "tesseract":
                tokens = _run_tesseract(img)
            else:
                raise ValueError(f"Unknown OCR engine: {name}")
            if tokens:
                return tokens, name
            errors.append(f"{name}: no text detected")
        except ImportError:
            errors.append(f"{name}: not installed")
        except Exception as exc:  # engine crash must not kill the document
            logger.warning("OCR engine %s failed: %s", name, exc)
            errors.append(f"{name}: {type(exc).__name__}")
            if name == "remote" and forced == "remote":
                raise ValueError(f"Remote OCR request failed: {exc}") from exc
    logger.warning("All OCR engines failed: %s", "; ".join(errors))
    return [], "none"


# ---------------------------------------------------------------------------
# Decoding helpers
# ---------------------------------------------------------------------------

def decode_image(data: bytes) -> np.ndarray:
    nparr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Unable to decode image data")
    return img


def _light_enhance(img: np.ndarray) -> np.ndarray:
    """Very light contrast normalisation only.

    Heavy cleanup (deskew/blur/binarize) costs CPU and frequently makes small
    print worse. The OCR engine already handles orientation.
    """
    if img.ndim == 3 and img.shape[2] == 3:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    else:
        gray = img
    if float(gray.mean()) > 235:  # already clean, skip CLAHE
        return img
    try:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l_channel, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        merged = cv2.merge([clahe.apply(l_channel), a_ch, b_ch])
        return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
    except cv2.error:
        return img


def _pdf_text_tokens(page: Any) -> tuple[list[Token], float, float]:
    """Extract exact word-level tokens + page size from a digital PDF page.

    ``words`` mode gives one box per word, which is what the table builder needs.
    ``dict`` mode returns one span per inserted string — on bills produced by
    ``insert_text`` that means a whole table row in a single box, which silently
    defeats column detection. So: words first, span boxes only as a fallback.
    """
    tokens: list[Token] = []
    for word in page.get_text("words"):
        x0, y0, x1, y1 = word[0], word[1], word[2], word[3]
        text = (word[4] or "").strip()
        if text:
            tokens.append(Token(text, [x0, y0, x1, y1], 1.0, "pdf"))

    if not tokens:  # unusual PDFs (outlined fonts, invisible layer, ...)
        data = page.get_text("dict")
        for block in data.get("blocks", []):
            if block.get("type") != 0:  # 0 = text
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = (span.get("text") or "").strip()
                    if not text:
                        continue
                    x0, y0, x1, y1 = span.get("bbox", (0, 0, 0, 0))
                    tokens.append(Token(text, [x0, y0, x1, y1], 1.0, "pdf"))
    return tokens, float(page.rect.width), float(page.rect.height)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def recognize(
    data: bytes,
    filename: str | None = None,
    *,
    max_pages: int | None = None,
    dpi: int | None = None,
) -> RecognitionResult:
    """Run the recognition layer. Blocking (CPU-bound) — call from a thread."""
    max_pages = max_pages or settings.OCR_MAX_PAGES
    dpi = dpi or settings.OCR_DPI
    timings: dict[str, float] = {}
    started = time.perf_counter()

    kind = sniff_kind(data)
    if kind is None:
        raise ValueError(
            f"Unsupported file type for {filename or 'upload'}: only PDF and images are accepted"
        )

    pages: list[PageArtifact] = []
    engine_used = "pdf_text"
    truncated = False

    if kind == "pdf":
        try:
            import pymupdf  # PyMuPDF >= 1.24
        except ImportError:  # pragma: no cover - legacy module name
            import fitz as pymupdf  # type: ignore

        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if doc.needs_pass:
                raise ValueError("PDF is password protected")
            page_total = doc.page_count
            for page_no in range(min(page_total, max_pages)):
                page = doc.load_page(page_no)
                t0 = time.perf_counter()
                tokens, width, height = _pdf_text_tokens(page)
                text = lines_to_text(build_lines(tokens))
                if tokens and _usable_text(text):
                    pages.append(
                        PageArtifact(page_no, width, height, tokens, "pdf_text", text)
                    )
                    timings[f"page_{page_no}_pdf_text_ms"] = (time.perf_counter() - t0) * 1000
                    continue
                # Scanned page -> rasterize and OCR.
                t1 = time.perf_counter()
                pix = page.get_pixmap(dpi=dpi)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                if pix.n == 4:
                    img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
                elif pix.n == 3:
                    img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
                else:
                    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                tokens, engine_used = _ocr_image(_light_enhance(img))
                pages.append(
                    PageArtifact(
                        page_no,
                        float(pix.width),
                        float(pix.height),
                        tokens,
                        "ocr",
                        lines_to_text(build_lines(tokens)),
                    )
                )
                timings[f"page_{page_no}_ocr_ms"] = (time.perf_counter() - t1) * 1000
            truncated = page_total > max_pages
        finally:
            doc.close()
    else:
        t0 = time.perf_counter()
        img = decode_image(data)
        h, w = img.shape[:2]
        tokens, engine_used = _ocr_image(_light_enhance(img))
        pages.append(
            PageArtifact(0, float(w), float(h), tokens, "ocr", lines_to_text(build_lines(tokens)))
        )
        timings["image_ocr_ms"] = (time.perf_counter() - t0) * 1000

    timings["total_ms"] = (time.perf_counter() - started) * 1000
    return RecognitionResult(
        pages=pages,
        engine=engine_used,
        elapsed_ms=timings,
        page_count=len(pages),
        truncated=truncated,
    )


def _usable_text(text: str, min_chars: int = 20) -> bool:
    """Is there enough real text to trust the PDF text layer?"""
    if not text or not text.strip():
        return False
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        return False
    alpha_lines = [line for line in lines if any(ch.isalpha() for ch in line)]
    ratio = len(alpha_lines) / len(lines)
    stripped = "".join(text.split())
    return ratio > 0.6 and len(stripped) > min_chars
