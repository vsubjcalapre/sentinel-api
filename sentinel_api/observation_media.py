from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from sentinel_api.errors import ValidationError
from sentinel_api.storage import MAX_OBJECT_BYTES

_FORMAT_BY_MIME = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}


def strip_image_metadata(content: bytes, *, content_type: str) -> bytes:
    expected_format = _FORMAT_BY_MIME.get(content_type)
    if expected_format is None:
        raise ValidationError("unsupported photo type")

    try:
        with Image.open(BytesIO(content)) as image:
            if image.format != expected_format:
                raise ValidationError("photo contents do not match the declared type")
            image.load()
            clean_image = ImageOps.exif_transpose(image)
            output = BytesIO()
            options: dict[str, object] = {"format": expected_format}
            if expected_format == "JPEG":
                options["quality"] = 90
                if clean_image.mode not in {"L", "RGB", "CMYK"}:
                    clean_image = clean_image.convert("RGB")
            elif expected_format == "WEBP":
                options["lossless"] = True
            clean_image.save(output, **options)
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError, ValueError) as error:
        raise ValidationError("photo could not be decoded safely") from error

    sanitized = output.getvalue()
    if not sanitized or len(sanitized) > MAX_OBJECT_BYTES:
        raise ValidationError("sanitized photo exceeds the 10 MB limit")
    return sanitized


__all__ = ["strip_image_metadata"]
