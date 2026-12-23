"""Offline OCR engine: 300 dpi grayscale rendering, orientation/perspective/deskew/denoise, Tesseract --psm 6.

Never sends bank data to any external API. Keeps per-page OCR text in data/ocr_audit/.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pymupdf
import pytesseract
from PIL import Image

from src.config import (
    MIN_OCR_TEXT_CHARS_NONBLANK,
    OCR_AUDIT_DIR,
    OCR_DPI,
    OCR_PSM,
    RENDERED_PAGES_DIR,
    REVIEW_CROPS_DIR,
    TESSERACT_BIN,
)

pytesseract.pytesseract.tesseract_cmd = TESSERACT_BIN


@dataclass
class OCRLine:
    text: str
    conf: float
    bbox_norm: tuple[float, float, float, float]  # (x0, y0, x1, y1) in 0..1
    words: list[dict] = field(default_factory=list)


@dataclass
class OCRPageResult:
    source_file: str
    page: int
    image_path: Path
    processed_image_path: Path
    text: str
    mean_conf: float
    extraction_method: str
    rotation_applied: int
    skew_angle: float
    is_blank: bool
    is_unreadable: bool
    lines: list[OCRLine] = field(default_factory=list)
    audit_text_path: Optional[Path] = None
    notes: list[str] = field(default_factory=list)
    img_width: int = 0
    img_height: int = 0


def _is_blank_image(gray: np.ndarray) -> bool:
    """Detect truly blank scanned pages (e.g., Harbourline_full_set.pdf page 2)."""
    # Use adaptive threshold / gradient so subtle paper grain does not look like ink
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    dark_ratio = float(np.mean(blur < 180))
    return dark_ratio < 0.002


def _detect_paper_quad_and_warp(color_bgr: np.ndarray) -> tuple[Optional[np.ndarray], bool]:
    """Dewarp a photo of a printout on a darker desk (e.g. Test 11 IMG_20261213_104512.pdf)."""
    gray = cv2.cvtColor(color_bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    blur = cv2.GaussianBlur(gray, (7, 7), 0)
    _, thresh = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None, False
    largest = max(contours, key=cv2.contourArea)
    area_ratio = cv2.contourArea(largest) / float(h * w)
    # Only warp if there's a clear sheet of paper covering 25%-94% of the frame (not a flat scan)
    if not (0.25 <= area_ratio <= 0.94):
        return None, False

    peri = cv2.arcLength(largest, True)
    approx = cv2.approxPolyDP(largest, 0.02 * peri, True)
    if len(approx) != 4:
        return None, False

    pts = approx.reshape(4, 2).astype("float32")
    # Order corners: top-left, top-right, bottom-right, bottom-left
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(-1)
    rect = np.zeros((4, 2), dtype="float32")
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]

    width_a = np.linalg.norm(rect[2] - rect[3])
    width_b = np.linalg.norm(rect[1] - rect[0])
    height_a = np.linalg.norm(rect[1] - rect[2])
    height_b = np.linalg.norm(rect[0] - rect[3])
    max_w = int(max(width_a, width_b))
    max_h = int(max(height_a, height_b))
    if max_w < 500 or max_h < 500:
        return None, False

    dst = np.array([[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]], dtype="float32")
    M = cv2.getPerspectiveTransform(rect, dst)
    warped = cv2.warpPerspective(color_bgr, M, (max_w, max_h))
    return warped, True


def _detect_orientation(gray: np.ndarray) -> int:
    """Detect 0/90/180/270 rotation using Tesseract OSD with keyword fallback."""
    # Downscale for faster OSD
    scale = min(1.0, 1400.0 / max(gray.shape))
    small = cv2.resize(gray, (0, 0), fx=scale, fy=scale) if scale < 1.0 else gray
    try:
        osd = pytesseract.image_to_osd(small, output_type=pytesseract.Output.DICT)
        rot = int(osd.get("rotate", 0))
        conf = float(osd.get("orientation_conf", 0.0))
        if rot in (90, 180, 270) and conf >= 1.5:
            return rot
    except Exception:
        pass
    return 0


def _rotate_image(img: np.ndarray, angle_cw: int) -> np.ndarray:
    if angle_cw == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if angle_cw == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if angle_cw == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _deskew_small_angle(gray: np.ndarray) -> tuple[np.ndarray, float]:
    """Correct small scan skew (typically 0.3° to 5°) via projection/minAreaRect."""
    h, w = gray.shape
    scale = min(1.0, 1200.0 / max(h, w))
    small = cv2.resize(gray, (0, 0), fx=scale, fy=scale) if scale < 1.0 else gray
    # Binary inverted text mask
    thr = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    # Dilate horizontally so text forms line blobs
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3))
    dilated = cv2.dilate(thr, kernel, iterations=1)
    contours, _ = cv2.findContours(dilated, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    angles: list[float] = []
    for cnt in contours:
        if cv2.contourArea(cnt) < 200:
            continue
        rect = cv2.minAreaRect(cnt)
        rw, rh = rect[1]
        if max(rw, rh) < 60:
            continue
        ang = rect[2]
        if rw < rh:
            ang = ang + 90
        if -10.0 <= ang <= 10.0:
            angles.append(ang)
    if not angles:
        return gray, 0.0
    median_angle = float(np.median(angles))
    if abs(median_angle) < 0.25:
        return gray, 0.0
    center = (w // 2, h // 2)
    M = cv2.getRotationMatrix2D(center, median_angle, 1.0)
    rotated = cv2.warpAffine(gray, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return rotated, median_angle


def _remove_background_and_denoise(gray: np.ndarray, remove_light_watermark: bool = False) -> np.ndarray:
    """Normalize uneven lighting / paper grain / faint watermarks for Tesseract."""
    # Estimate smooth background via large median/closing filter
    bg = cv2.GaussianBlur(gray, (51, 51), 0)
    norm = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    # Mild denoise
    norm = cv2.fastNlMeansDenoising(norm, h=6, templateWindowSize=7, searchWindowSize=21)
    if remove_light_watermark:
        # Push faint gray watermarks ("FILE COPY") and paper grain to pure white
        norm = np.where(norm > 185, 255, norm).astype(np.uint8)
        # Boost dark ink contrast
        norm = cv2.convertScaleAbs(norm, alpha=1.25, beta=-25)
    return norm


def _run_tesseract_with_lines(img: np.ndarray, psm: int = OCR_PSM) -> tuple[str, float, list[OCRLine]]:
    """Run Tesseract --psm 6 (preserving layout text + word boxes & confidences)."""
    config = f"--oem 3 --psm {psm} -c preserve_interword_spaces=1"
    # Full text
    text = pytesseract.image_to_string(img, config=config)
    # Word-level data for bounding boxes and confidence
    data = pytesseract.image_to_data(img, config=config, output_type=pytesseract.Output.DICT)
    h, w = img.shape[:2]

    grouped: dict[tuple[int, int, int], list[dict]] = {}
    confs: list[float] = []
    for i in range(len(data["text"])):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        conf = float(data["conf"][i])
        if conf >= 0:
            confs.append(conf)
        key = (int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i]))
        grouped.setdefault(key, []).append(
            {
                "text": txt,
                "conf": conf,
                "left": int(data["left"][i]),
                "top": int(data["top"][i]),
                "width": int(data["width"][i]),
                "height": int(data["height"][i]),
            }
        )

    lines: list[OCRLine] = []
    for key in sorted(grouped.keys()):
        ws = sorted(grouped[key], key=lambda d: d["left"])
        ltxt = " ".join(d["text"] for d in ws)
        x0 = min(d["left"] for d in ws) / float(w)
        y0 = min(d["top"] for d in ws) / float(h)
        x1 = max(d["left"] + d["width"] for d in ws) / float(w)
        y1 = max(d["top"] + d["height"] for d in ws) / float(h)
        valid_c = [d["conf"] for d in ws if d["conf"] >= 0]
        lconf = float(np.mean(valid_c)) if valid_c else 0.0
        lines.append(OCRLine(text=ltxt, conf=lconf, bbox_norm=(x0, y0, x1, y1), words=ws))

    # Sort lines top-to-bottom so multi-column OCR order is stable
    lines.sort(key=lambda l: (round(l.bbox_norm[1], 3), l.bbox_norm[0]))
    mean_conf = float(np.mean(confs)) if confs else 0.0
    return text, mean_conf, lines


def _ocr_quality_score(text: str, mean_conf: float) -> float:
    """Heuristic score preferring readable banking keywords & high confidence."""
    alnum = sum(c.isalnum() for c in text)
    if alnum < 20:
        return 0.0
    hits = len(
        re.findall(
            r"\b(DATE|PARTICULARS|DEBIT|CREDIT|BALANCE|WITHDRAWAL|DEPOSIT|NEFT|RTGS|IMPS|CMS|UTR|TOTAL|SAMPLE|PAYMENT|ADVICE|BANK|CHEQUE)\b",
            text,
            re.IGNORECASE,
        )
    )
    return mean_conf + min(hits * 2.5, 40.0)


def ocr_image_file(
    img_path: Path,
    source_file: str,
    page: int = 1,
    method_tag: str = "tesseract_psm6_embedded_img",
    force_watermark_clean: bool = False,
) -> OCRPageResult:
    """OCR a standalone image (e.g., Test 08 embedded screenshot)."""
    OCR_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    color = cv2.imread(str(img_path))
    if color is None:
        raise FileNotFoundError(f"Could not read image: {img_path}")
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    # Upscale small screenshots for cleaner Tesseract digit recognition
    if gray.shape[1] < 1800:
        scale = 2.0
        gray = cv2.resize(gray, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    text, mean_conf, lines = _run_tesseract_with_lines(gray, psm=OCR_PSM)
    proc_path = RENDERED_PAGES_DIR / f"{Path(source_file).stem}_p{page}_img_proc.png"
    RENDERED_PAGES_DIR.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(proc_path), gray)

    audit_path = OCR_AUDIT_DIR / f"{Path(source_file).stem}_p{page}_img.txt"
    audit_path.write_text(text, encoding="utf-8")
    return OCRPageResult(
        source_file=source_file,
        page=page,
        image_path=img_path,
        processed_image_path=proc_path,
        text=text,
        mean_conf=mean_conf,
        extraction_method=method_tag,
        rotation_applied=0,
        skew_angle=0.0,
        is_blank=False,
        is_unreadable=(mean_conf < 40.0 and len(text.strip()) < 60),
        lines=lines,
        audit_text_path=audit_path,
        img_width=int(gray.shape[1]),
        img_height=int(gray.shape[0]),
    )


def ocr_pdf_page(pdf_path: Path, page_num: int, use_cache: bool = False) -> OCRPageResult:
    """Rasterize a scanned PDF page at 300 dpi grayscale, handle orientation/skew/noise, OCR with --psm 6."""
    RENDERED_PAGES_DIR.mkdir(parents=True, exist_ok=True)
    OCR_AUDIT_DIR.mkdir(parents=True, exist_ok=True)

    stem = pdf_path.stem
    raw_gray_path = RENDERED_PAGES_DIR / f"{stem}_p{page_num}_raw.png"
    raw_color_path = RENDERED_PAGES_DIR / f"{stem}_p{page_num}_color.png"
    proc_path = RENDERED_PAGES_DIR / f"{stem}_p{page_num}_proc.png"
    audit_path = OCR_AUDIT_DIR / f"{stem}_p{page_num}.txt"

    # Always render 300 dpi grayscale (and color copy for photo dewarping & blue-stamp awareness)
    doc = pymupdf.open(str(pdf_path))
    pg = doc[page_num - 1]
    pix_gray = pg.get_pixmap(dpi=OCR_DPI, colorspace=pymupdf.csGRAY)
    pix_gray.save(str(raw_gray_path))
    pix_color = pg.get_pixmap(dpi=OCR_DPI, colorspace=pymupdf.csRGB)
    pix_color.save(str(raw_color_path))
    doc.close()

    gray = cv2.imread(str(raw_gray_path), cv2.IMREAD_GRAYSCALE)
    color = cv2.imread(str(raw_color_path), cv2.IMREAD_COLOR)
    notes: list[str] = []
    methods: list[str] = ["tesseract_psm6"]

    if _is_blank_image(gray):
        audit_path.write_text("", encoding="utf-8")
        return OCRPageResult(
            source_file=pdf_path.name,
            page=page_num,
            image_path=raw_color_path,
            processed_image_path=raw_gray_path,
            text="",
            mean_conf=0.0,
            extraction_method="skipped_blank_page",
            rotation_applied=0,
            skew_angle=0.0,
            is_blank=True,
            is_unreadable=False,
            audit_text_path=audit_path,
            notes=["blank_page"],
        )

    # 1. Check if this is a photo of a printout on a desk -> perspective dewarp
    warped, was_warped = _detect_paper_quad_and_warp(color)
    working_color = color
    if was_warped and warped is not None:
        working_color = warped
        gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
        methods.append("perspective_dewarp")
        notes.append("photo_perspective_dewarped")

    # 2. Check orientation (0/90/180/270) via OSD
    rot = _detect_orientation(gray)
    if rot != 0:
        gray = _rotate_image(gray, rot)
        working_color = _rotate_image(working_color, rot)
        methods.append(f"rot{rot}")
        notes.append(f"rotated_{rot}_deg")

    # 3. Mild skew correction
    gray_deskewed, skew_angle = _deskew_small_angle(gray)
    if abs(skew_angle) >= 0.25:
        gray = gray_deskewed
        methods.append("deskew")
        notes.append(f"deskewed_{skew_angle:.2f}_deg")

    # 4. Run baseline OCR on grayscale
    text_base, conf_base, lines_base = _run_tesseract_with_lines(gray, psm=OCR_PSM)
    best_text, best_conf, best_lines = text_base, conf_base, lines_base
    best_img = gray
    best_score = _ocr_quality_score(text_base, conf_base)
    best_methods = list(methods) + ["gray"]

    # 5. If OSD didn't catch rotation and quality is poor, try 90/180/270
    if best_score < 68.0 and rot == 0:
        for cand_rot in (180, 90, 270):
            cand_img = _rotate_image(gray, cand_rot)
            t_c, c_c, l_c = _run_tesseract_with_lines(cand_img, psm=OCR_PSM)
            sc = _ocr_quality_score(t_c, c_c)
            if sc > best_score + 5.0:
                best_score = sc
                best_text, best_conf, best_lines = t_c, c_c, l_c
                best_img = cand_img
                rot = cand_rot
                working_color = _rotate_image(working_color, cand_rot)
                best_methods = list(methods) + [f"rot{cand_rot}_fallback"]
                notes.append(f"rotated_{cand_rot}_deg_fallback")

    # 6. If quality is still suboptimal (noisy scan, old printout, watermark), try denoised/background-normalized
    if best_score < 85.0:
        denoised = _remove_background_and_denoise(best_img, remove_light_watermark=True)
        t_d, c_d, l_d = _run_tesseract_with_lines(denoised, psm=OCR_PSM)
        sc_d = _ocr_quality_score(t_d, c_d)
        if sc_d > best_score + 2.0:
            best_score = sc_d
            best_text, best_conf, best_lines = t_d, c_d, l_d
            best_img = denoised
            best_methods.append("bg_norm_watermark_clean")
            notes.append("denoised_watermark_cleaned")

    cv2.imwrite(str(proc_path), best_img)
    # Save upright color image for review crops (so reviewers don't have to tilt their head!)
    upright_color_path = RENDERED_PAGES_DIR / f"{stem}_p{page_num}_upright.png"
    cv2.imwrite(str(upright_color_path), working_color)
    audit_path.write_text(best_text, encoding="utf-8")

    # Detect unreadable / severely blurred scans (e.g., Eastmere_Capital_14-12-2026.pdf)
    bank_hits = len(
        re.findall(
            r"\b(DATE|PARTICULARS|DEBIT|CREDIT|BALANCE|WITHDRAWAL|DEPOSIT|NEFT|RTGS|IMPS|CMS|SAMPLE|PAYMENT|BANK|CHEQUE)\b",
            best_text,
            re.IGNORECASE,
        )
    )
    is_unreadable = (
        len(best_text.strip()) < MIN_OCR_TEXT_CHARS_NONBLANK
        or (best_conf < 42.0 and bank_hits < 3)
        or (best_conf < 30.0)
    )
    if is_unreadable:
        notes.append("unreadable_low_ocr_confidence")

    return OCRPageResult(
        source_file=pdf_path.name,
        page=page_num,
        image_path=upright_color_path,
        processed_image_path=proc_path,
        text=best_text,
        mean_conf=best_conf,
        extraction_method="+".join(best_methods),
        rotation_applied=rot,
        skew_angle=skew_angle,
        is_blank=False,
        is_unreadable=is_unreadable,
        lines=best_lines,
        audit_text_path=audit_path,
        notes=notes,
        img_width=int(best_img.shape[1]),
        img_height=int(best_img.shape[0]),
    )


def save_review_crop(
    image_path: Path,
    bbox_norm: Optional[tuple[float, float, float, float]],
    record_id: str,
) -> str:
    """Save a padded PNG crop of the source page around a review row for fast human audit."""
    if not image_path or not image_path.exists():
        return ""
    REVIEW_CROPS_DIR.mkdir(parents=True, exist_ok=True)
    img = Image.open(image_path)
    w, h = img.size
    if bbox_norm is None:
        # Save a reduced full-page thumbnail
        out_path = REVIEW_CROPS_DIR / f"{record_id}.png"
        thumb = img.copy()
        thumb.thumbnail((1200, 1600))
        thumb.save(out_path)
        return str(out_path.relative_to(REVIEW_CROPS_DIR.parent.parent))

    x0, y0, x1, y1 = bbox_norm
    pad_y = 0.025
    pad_x = 0.03
    px0 = max(0, int((x0 - pad_x) * w))
    py0 = max(0, int((y0 - pad_y) * h))
    px1 = min(w, int((x1 + pad_x) * w))
    py1 = min(h, int((y1 + pad_y) * h))
    if px1 - px0 < 20 or py1 - py0 < 20:
        px0, py0, px1, py1 = 0, 0, w, h
    crop = img.crop((px0, py0, px1, py1))
    out_path = REVIEW_CROPS_DIR / f"{record_id}.png"
    crop.save(out_path)
    return str(out_path.relative_to(REVIEW_CROPS_DIR.parent.parent))
