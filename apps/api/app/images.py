import logging
from datetime import datetime
from io import BytesIO
from typing import Optional

from PIL import Image

from . import config

log = logging.getLogger("gskt")

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC = True
except ImportError:
    HEIC = False
    log.error("pillow-heif is not installed: HEIC/HEIF photos (iPhone) will be rejected. Run: pip install pillow-heif")

# PIL only raises above 2x this; the real decoded-size cap is MAX_PIXELS (checked after JPEG draft scaling).
Image.MAX_IMAGE_PIXELS = 4 * config.MAX_PIXELS
_HEIF_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif")
_TRANSPOSE = {2: Image.FLIP_LEFT_RIGHT, 3: Image.ROTATE_180, 4: Image.FLIP_TOP_BOTTOM, 5: Image.TRANSPOSE,
              6: Image.ROTATE_270, 7: Image.TRANSVERSE, 8: Image.ROTATE_90}


class ImageTooLarge(ValueError):
    pass


class HeicUnsupported(ValueError):
    pass


def is_heif(data: bytes) -> bool:
    return data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS


def _exif_time(im: Image.Image) -> Optional[float]:
    try:
        exif = im.getexif()
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        if raw:
            return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        pass
    return None


def _fit(im: Image.Image, side: int) -> Image.Image:
    scale = side / max(im.size)
    if scale >= 1:
        return im
    return im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS, reducing_gap=3.0)


def _flatten(im: Image.Image) -> Image.Image:
    """RGB on a white background (a plain convert("RGB") turns transparent areas black)."""
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or "transparency" in im.info:
        im = im.convert("RGBA")
        background = Image.new("RGB", im.size, (255, 255, 255))
        background.paste(im, mask=im.getchannel("A"))
        return background
    return im.convert("RGB")


def _jpeg(im: Image.Image, quality: int) -> bytes:
    buf = BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def normalize(data: bytes) -> tuple[bytes, bytes, Optional[float]]:
    """Return (working jpeg, thumbnail jpeg, EXIF capture time)."""
    if not HEIC and is_heif(data):
        raise HeicUnsupported("HEIC not supported")
    try:
        im = Image.open(BytesIO(data))
    except Image.DecompressionBombError:
        raise ImageTooLarge("too many pixels")
    with im:
        if im.format == "JPEG":
            im.draft("RGB", (config.MAX_SIDE, config.MAX_SIDE))
        if im.width * im.height > config.MAX_PIXELS:
            raise ImageTooLarge(f"{im.width}x{im.height}")
        taken_at = _exif_time(im)
        method = _TRANSPOSE.get(im.getexif().get(0x0112))
        if im.mode not in ("RGB", "RGBA", "L", "LA"):
            im = im.convert("RGBA" if "transparency" in im.info or im.mode in ("PA", "La") else "RGB")
        main = _flatten(_fit(im, config.MAX_SIDE))
        if method is not None:
            main = main.transpose(method)
        return _jpeg(main, 85), _jpeg(_fit(main, config.THUMB_SIDE), 72), taken_at


def capture_time(path) -> Optional[float]:
    try:
        with Image.open(path) as im:
            return _exif_time(im)
    except Exception:
        return None
