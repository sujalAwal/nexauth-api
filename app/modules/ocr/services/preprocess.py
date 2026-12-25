"""Image preprocessing for local OCR and the remote extraction service.

The original uploaded file is never modified.  This module produces a derived
``PreparedImage`` that is:
  * safely decoded (EXIF orientation applied, pixel bomb guarded),
  * quality-checked (blur / brightness / glare metrics),
  * rotated upright (optional OCR-scored orientation detection),
  * cropped to the document quadrilateral and deskewed when confident,
  * conservatively enhanced (colour preserved; no blind binarisation),
  * resized and encoded to a bounded remote payload (metadata stripped).
"""

from __future__ import annotations

import io
import logging
import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import settings

logger = logging.getLogger(__name__)


class PreprocessError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreparedImage:
    image: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)
    flags: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {**self.metadata, "flags": self.flags}


# ---------------------------------------------------------------------------
# Decode
# ---------------------------------------------------------------------------

def _decode_with_pillow(data: bytes) -> tuple[np.ndarray, dict[str, Any]]:
    max_pixels = int(getattr(settings, "OCR_PREPROCESS_MAX_PIXELS", 50_000_000))
    try:
        with Image.open(io.BytesIO(data)) as img:
            if getattr(img, "n_frames", 1) > 1:
                img.seek(0)
            width, height = img.size
            if width * height > max_pixels:
                raise PreprocessError(
                    "image_too_large",
                    f"Image has {width}x{height} pixels; maximum is {max_pixels}",
                )
            img.load()
            exif_applied = False
            try:
                transposed = ImageOps.exif_transpose(img)
                exif_applied = transposed is not img
                img = transposed
            except Exception:
                exif_applied = False
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                rgb = background
            else:
                rgb = img.convert("RGB")
            arr = np.asarray(rgb, dtype=np.uint8)
            bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            return bgr, {
                "decoded_width": int(width),
                "decoded_height": int(height),
                "exif_orientation_applied": bool(exif_applied),
            }
    except PreprocessError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PreprocessError("invalid_image", f"Unable to decode image: {exc}") from exc
    except Exception as exc:
        if type(exc).__name__ == "DecompressionBombError":
            raise PreprocessError("image_too_large", "Image pixel count exceeds safety limit") from exc
        raise PreprocessError("invalid_image", f"Unable to decode image: {type(exc).__name__}") from exc


def decode_image(data: bytes) -> np.ndarray:
    """Backwards-compatible helper: decode to BGR (now EXIF-aware)."""
    img, _ = _decode_with_pillow(data)
    return img


# ---------------------------------------------------------------------------
# Quality metrics
# ---------------------------------------------------------------------------

def _quality_metrics(img: np.ndarray) -> dict[str, float]:
    h, w = img.shape[:2]
    scale = min(1.0, 1000.0 / max(h, w)) if max(h, w) else 1.0
    small = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else img
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    blur = float(lap.var())
    mean = float(gray.mean())
    std = float(gray.std())
    # Glare = saturated bright blobs that do NOT touch the image border.  A
    # normal white page background touches the border and must not be flagged.
    bright = (gray >= 248).astype(np.uint8)
    glare_pixels = 0
    try:
        num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(bright, connectivity=4)
        total_px = float(gray.size) or 1.0
        for label in range(1, num_labels):
            x, y, w, h, area = stats[label]
            touches_border = x <= 1 or y <= 1 or (x + w) >= gray.shape[1] - 1 or (y + h) >= gray.shape[0] - 1
            if not touches_border and area >= max(64, total_px * 0.004):
                glare_pixels += int(area)
        glare_ratio = glare_pixels / total_px
    except cv2.error:
        glare_ratio = 0.0
    # Illumination gradient: corner mean vs centre mean.
    gh, gw = gray.shape[:2]
    border = np.concatenate([
        gray[: max(1, gh // 10), :].ravel(),
        gray[-max(1, gh // 10):, :].ravel(),
        gray[:, : max(1, gw // 10)].ravel(),
        gray[:, -max(1, gw // 10):].ravel(),
    ])
    centre = gray[gh // 4: (3 * gh) // 4, gw // 4: (3 * gw) // 4].ravel()
    shadow_delta = float(abs(border.mean() - centre.mean())) if border.size and centre.size else 0.0
    return {
        "blur_laplacian_var": round(blur, 2),
        "brightness_mean": round(mean, 2),
        "brightness_std": round(std, 2),
        "glare_ratio": round(glare_ratio, 4),
        "shadow_delta": round(shadow_delta, 2),
    }


def _quality_flags(metrics: dict[str, float]) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    blur_threshold = float(getattr(settings, "OCR_PREPROCESS_BLUR_THRESHOLD", 45.0))
    if metrics["blur_laplacian_var"] < blur_threshold:
        flags.append({
            "code": "blur_risk",
            "detail": f"Image sharpness score {metrics['blur_laplacian_var']} < {blur_threshold}",
            "fields": [],
        })
    if metrics["brightness_mean"] < float(getattr(settings, "OCR_PREPROCESS_MIN_BRIGHTNESS", 25.0)):
        flags.append({"code": "image_too_dark", "detail": "Image is too dark to read reliably", "fields": []})
    if metrics["glare_ratio"] > float(getattr(settings, "OCR_PREPROCESS_MAX_GLARE", 0.12)):
        flags.append({"code": "glare_risk", "detail": "Large glare / saturated area detected", "fields": []})
    if metrics["shadow_delta"] > float(getattr(settings, "OCR_PREPROCESS_MAX_SHADOW_DELTA", 70.0)):
        flags.append({"code": "shadow_risk", "detail": "Uneven lighting / shadow detected", "fields": []})
    return flags


def _reject_if_unusable(img: np.ndarray, metrics: dict[str, float]) -> None:
    h, w = img.shape[:2]
    min_side = int(getattr(settings, "OCR_PREPROCESS_MIN_SIDE", 80))
    if min(w, h) < min_side:
        raise PreprocessError("image_too_small", f"Image {w}x{h} is too small to process")
    if metrics["brightness_mean"] < 15.0:
        raise PreprocessError("image_too_dark", "Image is too dark to extract text")
    if metrics["brightness_std"] < 2.0:
        raise PreprocessError("image_blank", "Image appears blank or completely flat")


# ---------------------------------------------------------------------------
# Orientation
# ---------------------------------------------------------------------------

def _rotate_bound(img: np.ndarray, angle: float) -> np.ndarray:
    angle = angle % 360
    if angle == 0:
        return img
    h, w = img.shape[:2]
    if angle == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if angle == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if angle == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_w, new_h = int(h * sin + w * cos), int(h * cos + w * sin)
    matrix[0, 2] += new_w / 2 - w / 2
    matrix[1, 2] += new_h / 2 - h / 2
    return cv2.warpAffine(img, matrix, (new_w, new_h), borderValue=(255, 255, 255))


def _ocr_orientation_score(img: np.ndarray, rotation: int) -> tuple[float, int]:
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
    except Exception:
        return 0.0, 0
    global _ORIENTATION_ENGINE
    try:
        engine = _ORIENTATION_ENGINE
    except NameError:
        try:
            _ORIENTATION_ENGINE = RapidOCR()
            engine = _ORIENTATION_ENGINE
        except Exception:
            return 0.0, 0
    try:
        candidate = _rotate_bound(img, rotation)
        h, w = candidate.shape[:2]
        scale = min(1.0, 720.0 / max(h, w)) if max(h, w) else 1.0
        if scale < 1.0:
            candidate = cv2.resize(candidate, (max(1, int(w * scale)), max(1, int(h * scale))))
        result, _ = engine(candidate)
        if not result:
            return 0.0, 0
        # count only horizontal text boxes, so sideways angles score low
        scores = [
            float(item[2]) for item in result
            if str(item[1]).strip()
            and math.dist(item[0][0], item[0][1]) >= math.dist(item[0][0], item[0][3])
        ]
        if not scores:
            return 0.0, 0
        # Favour more recognised text and higher confidence.
        return float(np.mean(scores)) * min(len(scores), 50) + len(scores) * 0.5, len(scores)
    except Exception:
        return 0.0, 0


def _auto_orient(img: np.ndarray, metadata: dict[str, Any]) -> np.ndarray:
    enabled = bool(getattr(settings, "OCR_PREPROCESS_AUTO_ORIENT", True))
    metadata["rotation_deg"] = 0
    if not enabled:
        return img
    scores: dict[int, tuple[float, int]] = {}
    for angle in (0, 90, 180, 270):
        scores[angle] = _ocr_orientation_score(img, angle)
    ranked = sorted(scores.items(), key=lambda kv: kv[1][0], reverse=True)
    best_angle, (best_score, best_tokens) = ranked[0]
    second_score = ranked[1][1][0] if len(ranked) > 1 else 0.0
    metadata["orientation_scores"] = {str(k): round(v[0], 2) for k, v in scores.items()}
    if best_tokens >= 2 and best_score > 0 and best_score >= second_score * 1.15:
        if best_angle != 0:
            img = _rotate_bound(img, best_angle)
            metadata["rotation_deg"] = int(best_angle)
        return img
    return img


# ---------------------------------------------------------------------------
# Document detection / crop / deskew
# ---------------------------------------------------------------------------

def _order_quad(points: np.ndarray) -> np.ndarray:
    pts = points.reshape(4, 2).astype("float32")
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).reshape(-1)
    ordered = np.zeros((4, 2), dtype="float32")
    ordered[0] = pts[np.argmin(s)]
    ordered[2] = pts[np.argmax(s)]
    ordered[1] = pts[np.argmin(d)]
    ordered[3] = pts[np.argmax(d)]
    return ordered


def _crop_document(img: np.ndarray, metadata: dict[str, Any]) -> tuple[np.ndarray, list[dict[str, Any]]]:
    flags: list[dict[str, Any]] = []
    try:
        h, w = img.shape[:2]
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(gray, 40, 120)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        edges = cv2.dilate(edges, kernel, iterations=2)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return img, flags
        contours = sorted(contours, key=cv2.contourArea, reverse=True)
        image_area = float(h * w)
        quad: np.ndarray | None = None
        for contour in contours[:5]:
            area = cv2.contourArea(contour)
            if area < image_area * 0.20:
                continue
            peri = cv2.arcLength(contour, True)
            approx = cv2.approxPolyDP(contour, 0.02 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                quad = approx
                break
        if quad is None:
            return img, flags
        top_left, top_right, bottom_right, bottom_left = _order_quad(quad)
        width_top = np.linalg.norm(top_right - top_left)
        width_bottom = np.linalg.norm(bottom_right - bottom_left)
        height_left = np.linalg.norm(bottom_left - top_left)
        height_right = np.linalg.norm(bottom_right - top_right)
        out_w = int(max(width_top, width_bottom))
        out_h = int(max(height_left, height_right))
        if out_w < 80 or out_h < 80 or out_w * out_h < image_area * 0.20:
            return img, flags
        dst = np.array(
            [[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]],
            dtype="float32",
        )
        matrix = cv2.getPerspectiveTransform(
            np.array([top_left, top_right, bottom_right, bottom_left], dtype="float32"), dst
        )
        warped = cv2.warpPerspective(img, matrix, (out_w, out_h), borderValue=(255, 255, 255))
        metadata["crop_box"] = [int(round(v)) for v in quad.reshape(-1).tolist()]
        metadata["crop_applied"] = True
        return warped, flags
    except Exception:
        logger.debug("Document crop failed; using full image", exc_info=True)
        return img, flags


def _deskew(img: np.ndarray, metadata: dict[str, Any]) -> np.ndarray:
    metadata["deskew_deg"] = 0.0
    if not bool(getattr(settings, "OCR_PREPROCESS_DESKEW", True)):
        return img
    try:
        h, w = img.shape[:2]
        scale = min(1.0, 1000.0 / max(h, w))
        small = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1 else img
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 50, 150, apertureSize=3)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, 80, minLineLength=60, maxLineGap=10)
        if lines is None:
            return img
        angles = []
        for line in lines[:, 0]:
            x1, y1, x2, y2 = line
            if x2 == x1:
                continue
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            if -15.0 < angle < 15.0:
                angles.append(angle)
        if len(angles) < 3:
            return img
        angle = float(np.median(angles))
        if abs(angle) < 0.4 or abs(angle) > 12.0:
            return img
        rotated = _rotate_bound(img, -angle)
        metadata["deskew_deg"] = round(angle, 2)
        return rotated
    except Exception:
        logger.debug("Deskew failed; keeping image as-is", exc_info=True)
        return img


# ---------------------------------------------------------------------------
# Enhancement / resize / encoding
# ---------------------------------------------------------------------------

def _enhance(img: np.ndarray, metrics: dict[str, float], metadata: dict[str, Any]) -> np.ndarray:
    """Conservative colour-preserving contrast correction; no binarisation."""
    metadata["enhancement"] = "none"
    try:
        need_contrast = (
            metrics.get("brightness_std", 0) < 55
            or metrics.get("shadow_delta", 0) > float(getattr(settings, "OCR_PREPROCESS_MAX_SHADOW_DELTA", 70.0))
        )
        if not need_contrast:
            return img
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l_channel, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8))
        merged = cv2.merge([clahe.apply(l_channel), a_ch, b_ch])
        metadata["enhancement"] = "clahe_low"
        return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
    except cv2.error:
        return img


def _resize(img: np.ndarray, metadata: dict[str, Any], *, max_edge: int | None = None) -> np.ndarray:
    h, w = img.shape[:2]
    max_edge = max_edge or int(getattr(settings, "OCR_REMOTE_MAX_EDGE", 2400))
    scale = 1.0
    longest = max(h, w)
    if longest > max_edge:
        scale = max_edge / float(longest)
    elif longest < int(getattr(settings, "OCR_PREPROCESS_UPSCALE_BELOW", 1000)):
        scale = min(2.0, 1600.0 / max(1, longest))
    if abs(scale - 1.0) < 0.01:
        metadata["scale"] = 1.0
        return img
    new_w, new_h = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    metadata["scale"] = round(scale, 4)
    return cv2.resize(img, (new_w, new_h), interpolation=interp)


def encode_for_remote(prepared: PreparedImage) -> tuple[bytes, str, str]:
    """Return (bytes, filename, mime_type), bounded by max payload size."""
    img = prepared.image
    fmt = str(getattr(settings, "OCR_REMOTE_IMAGE_FORMAT", "jpeg")).lower()
    quality = int(getattr(settings, "OCR_REMOTE_JPEG_QUALITY", 90))
    max_bytes = int(getattr(settings, "OCR_REMOTE_MAX_IMAGE_MB", 5.0) * 1024 * 1024)
    work = img
    while True:
        ok = True
        if fmt == "png":
            ok, encoded = cv2.imencode(".png", work)
            mime, ext = "image/png", "png"
        else:
            rgb = cv2.cvtColor(work, cv2.COLOR_BGR2RGB)
            buf = io.BytesIO()
            Image.fromarray(rgb).save(
                buf, format="JPEG", quality=quality, optimize=True, subsampling=0
            )
            encoded = np.frombuffer(buf.getvalue(), dtype=np.uint8)
            mime, ext = "image/jpeg", "jpg"
        if fmt == "png" and not ok:
            raise PreprocessError("image_encode_failed", "Unable to encode image for upload")
        data = encoded.tobytes()
        if len(data) <= max_bytes:
            prepared.metadata["encoded_format"] = ext
            prepared.metadata["encoded_quality"] = quality if ext == "jpg" else None
            prepared.metadata["encoded_bytes"] = len(data)
            return data, f"page.{ext}", mime
        # Too large: reduce quality once, then downscale.
        if ext == "jpg" and quality > 65:
            quality -= 15
            continue
        h, w = work.shape[:2]
        work = cv2.resize(work, (max(1, int(w * 0.8)), max(1, int(h * 0.8))), interpolation=cv2.INTER_AREA)
        prepared.metadata["payload_downscaled"] = True


def _run_pipeline(
    img: np.ndarray,
    *,
    metadata: dict[str, Any],
    for_remote: bool,
) -> PreparedImage:
    img = _auto_orient(img, metadata)
    metrics = _quality_metrics(img)
    _reject_if_unusable(img, metrics)
    metadata["original_width"], metadata["original_height"] = int(img.shape[1]), int(img.shape[0])
    flags = _quality_flags(metrics)
    metadata["quality"] = metrics

    if getattr(settings, "OCR_PREPROCESS_AUTO_CROP", False):
        img, crop_flags = _crop_document(img, metadata)
        flags.extend(crop_flags)
    img = _deskew(img, metadata)
    metrics_after = _quality_metrics(img)
    img = _enhance(img, metrics_after, metadata)
    img = _resize(img, metadata, max_edge=settings.OCR_REMOTE_MAX_EDGE if for_remote else None)
    metadata["width"], metadata["height"] = int(img.shape[1]), int(img.shape[0])
    return PreparedImage(image=img, metadata=metadata, flags=flags)


def prepare_image(data: bytes, *, for_remote: bool = False) -> PreparedImage:
    """Decode and preprocess an uploaded image."""
    img, metadata = _decode_with_pillow(data)
    return _run_pipeline(img, metadata=metadata, for_remote=for_remote)


def prepare_raster(img: np.ndarray, *, for_remote: bool = False) -> PreparedImage:
    """Preprocess a page already rasterised from a PDF (BGR ndarray)."""
    metadata: dict[str, Any] = {
        "decoded_width": int(img.shape[1]),
        "decoded_height": int(img.shape[0]),
        "exif_orientation_applied": False,
    }
    return _run_pipeline(img.copy(), metadata=metadata, for_remote=for_remote)


def prepare_file_for_remote(data: bytes) -> tuple[PreparedImage, bytes, str, str]:
    prepared = prepare_image(data, for_remote=True)
    encoded, filename, mime = encode_for_remote(prepared)
    return prepared, encoded, filename, mime


def prepare_raster_for_remote(img: np.ndarray) -> tuple[PreparedImage, bytes, str, str]:
    prepared = prepare_raster(img, for_remote=True)
    encoded, filename, mime = encode_for_remote(prepared)
    return prepared, encoded, filename, mime
