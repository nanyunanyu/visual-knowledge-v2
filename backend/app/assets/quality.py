"""Image decoding, quality gate, file SHA-256, and canonical pixel SHA-256."""
from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from PIL import Image, ImageFilter, UnidentifiedImageError


@dataclass(frozen=True)
class ImageCheckResult:
    sha256: str
    pixel_sha256: str
    width: int
    height: int
    mime_type: str
    quality: str  # pass | review | reject | below_resolution
    note: str


def compute_pixel_sha256(image: Image.Image) -> str:
    """Hash canonical RGB pixel data to detect re-encoded identical images."""
    rgb = image.convert("RGB")
    header = f"{rgb.width}x{rgb.height}:".encode("ascii")
    hasher = hashlib.sha256()
    hasher.update(header)
    hasher.update(rgb.tobytes())
    return hasher.hexdigest()


def inspect_image(
    blob: bytes,
    *,
    minimum_resolution: tuple[int, int] | None = None,
) -> ImageCheckResult:
    sha256 = hashlib.sha256(blob).hexdigest()
    try:
        with Image.open(io.BytesIO(blob)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            if fmt not in {"JPEG", "PNG"}:
                return ImageCheckResult(sha256, "", width, height, "", "reject", f"不支持的图像格式：{fmt or 'unknown'}")
            mime_type = "image/png" if fmt == "PNG" else "image/jpeg"
            if minimum_resolution:
                long_edge, short_edge = minimum_resolution
                if max(width, height) < long_edge or min(width, height) < short_edge:
                    return ImageCheckResult(
                        sha256,
                        "",
                        width,
                        height,
                        mime_type,
                        "below_resolution",
                        f"原图 {width}×{height} 低于采集门槛 {long_edge}×{short_edge}",
                    )
            img.verify()

        with Image.open(io.BytesIO(blob)) as img:
            pixel_sha256 = compute_pixel_sha256(img)
            if min(width, height) < 320:
                return ImageCheckResult(
                    sha256,
                    pixel_sha256,
                    width,
                    height,
                    mime_type,
                    "review",
                    f"图片分辨率偏低：{width}×{height}，建议人工确认细节是否可辨。",
                )
            gray = img.convert("L").resize((256, 256))
            edges = gray.filter(ImageFilter.FIND_EDGES)
            pixels = list(edges.get_flattened_data())
            avg = sum(pixels) / len(pixels)
            variance = sum((p - avg) ** 2 for p in pixels) / len(pixels)
            if variance < 12:
                return ImageCheckResult(
                    sha256,
                    pixel_sha256,
                    width,
                    height,
                    mime_type,
                    "review",
                    "图像边缘细节较少，可能模糊或内容过于空白，请人工确认。",
                )
            return ImageCheckResult(
                sha256,
                pixel_sha256,
                width,
                height,
                mime_type,
                "pass",
                f"图片可读取，分辨率 {width}×{height}。",
            )
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return ImageCheckResult(sha256, "", 0, 0, "", "reject", "图片无法解码或文件已损坏。")
