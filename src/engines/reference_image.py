"""
Reading and adapting a reference image, with Pillow (already a declared
dependency).

Orientation. The EXIF orientation tag (8 values: 4 rotations, 4 of them
mirrored) is applied by both ComfyUI (``LoadImage``) and Forge (its API
decoder) themselves, exactly once, when they receive a file. Everything
here therefore speaks in terms of the size AFTER orientation. When a copy
of the reference has to be produced in memory (pure crop for Forge), the
orientation is applied once while producing it and the copy is saved with
NO orientation tag, so the receiving engine cannot apply it a second time.
When no pixel needs to change, the original bytes are sent untouched and
the engine applies the orientation itself, once.

The original reference file is only ever read, never written.
"""

import io
from pathlib import Path
from typing import Tuple

from PIL import Image, ImageOps

from src.engines.output_size_plan import SIZE_MODE_REFERENCE, OutputSizePlan

EXIF_ORIENTATION_TAG = 0x0112

# Orientation values that swap width and height (the transposed and
# rotated-by-quarter-turn ones, mirrored or not).
_QUARTER_TURN_ORIENTATIONS = (5, 6, 7, 8)

# Modes PNG can store as they are; anything else (CMYK, YCbCr, ...) is
# converted to RGB before the in-memory copy is encoded.
_PNG_NATIVE_MODES = ("1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA")


class ReferenceImageError(Exception):
    """The image file cannot be read, or no longer matches what was planned."""


def read_oriented_size(path) -> Tuple[int, int]:
    """
    (width, height) of the image after its EXIF orientation. The whole
    image is decoded, so a truncated or corrupt file is reported here
    rather than later by the engine. Raises ReferenceImageError for any
    file that cannot be read as an image.
    """
    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
            orientation = image.getexif().get(EXIF_ORIENTATION_TAG)
    except Exception as error:
        raise ReferenceImageError(
            f"Impossible de lire l'image « {Path(str(path)).name} » : {error}"
        ) from error

    if orientation in _QUARTER_TURN_ORIENTATIONS:
        width, height = height, width

    return width, height


def prepare_reference_bytes(path, plan: OutputSizePlan) -> bytes:
    """
    The bytes to send to an engine that cannot crop by itself (Forge).

    * Custom size: the original bytes, untouched -- the engine resizes.
    * Reference size, nothing to remove: the original bytes, untouched.
    * Reference size with a pure crop to do: a PNG copy, orientation
      applied once and removed from the copy, centred crop applied, no
      resampling. The original file is not modified.

    The file is re-checked against the plan: if it changed since the plan
    was made, ReferenceImageError is raised instead of sending something
    different from what the user was shown.
    """
    try:
        original = Path(path).read_bytes()
    except OSError as error:
        raise ReferenceImageError(
            f"Impossible de lire l'image « {Path(str(path)).name} » : {error}"
        ) from error

    if plan.size_mode != SIZE_MODE_REFERENCE or not plan.needs_pure_crop:
        return original

    try:
        with Image.open(io.BytesIO(original)) as opened:
            opened.load()
            oriented = ImageOps.exif_transpose(opened)
    except Exception as error:
        raise ReferenceImageError(
            f"Impossible de lire l'image « {Path(str(path)).name} » : {error}"
        ) from error

    if oriented.size != (plan.source_width, plan.source_height):
        raise ReferenceImageError(
            f"L'image « {Path(str(path)).name} » a changé depuis la sélection "
            f"({oriented.size[0]} × {oriented.size[1]} px au lieu de "
            f"{plan.source_width} × {plan.source_height} px) : sélectionnez-la à nouveau."
        )

    cropped = oriented.crop(
        (
            plan.crop_left,
            plan.crop_top,
            plan.source_width - plan.crop_right,
            plan.source_height - plan.crop_bottom,
        )
    )
    if cropped.mode not in _PNG_NATIVE_MODES:
        cropped = cropped.convert("RGB")

    save_options = {}
    icc_profile = oriented.info.get("icc_profile")
    if icc_profile:
        save_options["icc_profile"] = icc_profile

    buffer = io.BytesIO()
    # No "exif" argument: the copy carries no orientation tag, so the
    # engine cannot apply the orientation a second time.
    cropped.save(buffer, format="PNG", **save_options)
    return buffer.getvalue()
