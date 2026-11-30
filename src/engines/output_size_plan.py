"""
Output size of an image-to-image generation that uses a reference image.

Pure geometry: no Qt, no file access, no engine call. Given the size of the
reference (after its EXIF orientation is applied -- both ComfyUI and Forge
apply it themselves) and the user's size choice, this module decides:

* which output size is asked of the engine;
* how the reference is adapted to it (a pure crop, a crop to the requested
  proportions followed by a scale, or a stretch);
* what the interface tells the user before the generation starts.

Two size modes exist:

``reference``
    The output has the size of the reference rounded DOWN to a multiple of 8
    on each side. The adaptation is a pure crop: the few surplus pixels
    (0 to 7 per side) are removed around the centre -- ``remainder // 2``
    on the left/top, the rest on the right/bottom. Nothing is resampled.
    This is NOT a rescale: a 941 px wide reference becomes 936 px wide by
    losing 5 columns (2 left, 3 right), not by being resized to 936 px.
    ComfyUI's VAE encoder does exactly this crop by itself; for Forge the
    crop is done in memory before the reference is sent.

``custom``
    The output has the size chosen by the user. A reference whose
    proportions differ is either cropped around the centre to the requested
    proportions and then scaled (``crop``), or stretched (``stretch``).

The interface limits (64 px minimum, 2048 px maximum, multiples of 8) are
limits of the interface. They do not guarantee that any size below them
fits in video memory.
"""

from dataclasses import dataclass
from typing import Optional, Tuple

MIN_DIMENSION = 64
MAX_DIMENSION = 2048
DIMENSION_STEP = 8

SIZE_MODE_REFERENCE = "reference"
SIZE_MODE_CUSTOM = "custom"
SIZE_MODES = (SIZE_MODE_REFERENCE, SIZE_MODE_CUSTOM)

ASPECT_MODE_CROP = "crop"
ASPECT_MODE_STRETCH = "stretch"
ASPECT_MODES = (ASPECT_MODE_CROP, ASPECT_MODE_STRETCH)

REFERENCE_TOO_SMALL = "too_small"
REFERENCE_TOO_LARGE = "too_large"


class OutputSizeError(ValueError):
    """A size choice that cannot be turned into a plan."""


@dataclass(frozen=True)
class OutputSizePlan:
    """
    source_*: size of the reference after EXIF orientation.
    output_*: size asked of the engine.
    aspect_mode: "" in reference mode (no proportion choice applies),
    "crop" or "stretch" in custom mode.
    crop_*: pixels removed on each side by the pure crop of the reference
    mode (all 0 in custom mode, where the crop is proportional).
    """

    size_mode: str
    aspect_mode: str
    source_width: int
    source_height: int
    output_width: int
    output_height: int
    crop_left: int = 0
    crop_top: int = 0
    crop_right: int = 0
    crop_bottom: int = 0

    @property
    def needs_pure_crop(self) -> bool:
        return bool(self.crop_left or self.crop_top or self.crop_right or self.crop_bottom)

    @property
    def is_same_size_as_source(self) -> bool:
        return (
            self.output_width == self.source_width
            and self.output_height == self.source_height
        )


def reference_mode_problems(width: int, height: int) -> Tuple[str, ...]:
    """
    Reasons why the "reference size" mode is unavailable for a reference of
    this size (empty tuple: it is available). Both reasons can apply to a
    very elongated reference.
    """
    problems = []
    if min(width, height) < MIN_DIMENSION:
        problems.append(REFERENCE_TOO_SMALL)
    if max(width, height) > MAX_DIMENSION:
        problems.append(REFERENCE_TOO_LARGE)
    return tuple(problems)


def validate_custom_size(width, height) -> None:
    for name, value in (("largeur", width), ("hauteur", height)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise OutputSizeError(f"La {name} doit être un nombre entier de pixels.")
        if value < MIN_DIMENSION or value > MAX_DIMENSION:
            raise OutputSizeError(
                f"La {name} doit être comprise entre {MIN_DIMENSION} et {MAX_DIMENSION} px."
            )
        if value % DIMENSION_STEP != 0:
            raise OutputSizeError(
                f"La {name} doit être un multiple de {DIMENSION_STEP}."
            )


def _validate_source(width, height) -> None:
    for value in (width, height):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise OutputSizeError("La taille de la référence est invalide.")


def plan_reference_mode(source_width: int, source_height: int) -> OutputSizePlan:
    _validate_source(source_width, source_height)

    problems = reference_mode_problems(source_width, source_height)
    if problems:
        raise OutputSizeError(
            "La taille de la référence n'est pas utilisable telle quelle "
            f"({source_width} × {source_height} px) : choisissez une taille personnalisée."
        )

    remainder_width = source_width % DIMENSION_STEP
    remainder_height = source_height % DIMENSION_STEP
    crop_left = remainder_width // 2
    crop_top = remainder_height // 2

    return OutputSizePlan(
        size_mode=SIZE_MODE_REFERENCE,
        aspect_mode="",
        source_width=source_width,
        source_height=source_height,
        output_width=source_width - remainder_width,
        output_height=source_height - remainder_height,
        crop_left=crop_left,
        crop_top=crop_top,
        crop_right=remainder_width - crop_left,
        crop_bottom=remainder_height - crop_top,
    )


def plan_custom_size(
    source_width: int,
    source_height: int,
    output_width: int,
    output_height: int,
    aspect_mode: str,
) -> OutputSizePlan:
    _validate_source(source_width, source_height)
    validate_custom_size(output_width, output_height)
    if aspect_mode not in ASPECT_MODES:
        raise OutputSizeError(f"Mode de proportions inconnu : {aspect_mode!r}.")

    return OutputSizePlan(
        size_mode=SIZE_MODE_CUSTOM,
        aspect_mode=aspect_mode,
        source_width=source_width,
        source_height=source_height,
        output_width=output_width,
        output_height=output_height,
    )


def build_output_plan(
    source_size: Tuple[int, int],
    size_mode: str,
    aspect_mode: str = ASPECT_MODE_CROP,
    custom_size: Optional[Tuple[int, int]] = None,
) -> OutputSizePlan:
    source_width, source_height = source_size

    if size_mode == SIZE_MODE_REFERENCE:
        return plan_reference_mode(source_width, source_height)

    if size_mode == SIZE_MODE_CUSTOM:
        if custom_size is None:
            raise OutputSizeError("Une taille personnalisée est requise.")
        return plan_custom_size(
            source_width, source_height, custom_size[0], custom_size[1], aspect_mode
        )

    raise OutputSizeError(f"Mode de taille inconnu : {size_mode!r}.")


def kept_source_extent(plan: OutputSizePlan) -> Tuple[float, float]:
    """
    Size, in source pixels, of the part of the reference that ends up in the
    output before any scaling. A pure crop (reference mode) and a
    proportional crop (custom + crop) keep less than the whole reference; a
    stretch and an identical size keep all of it.
    """
    source_width, source_height = plan.source_width, plan.source_height

    if plan.size_mode == SIZE_MODE_REFERENCE:
        return (
            float(source_width - plan.crop_left - plan.crop_right),
            float(source_height - plan.crop_top - plan.crop_bottom),
        )

    if plan.aspect_mode == ASPECT_MODE_CROP:
        source_ratio = source_width / source_height
        output_ratio = plan.output_width / plan.output_height
        if source_ratio > output_ratio:
            return (source_height * output_ratio, float(source_height))
        if source_ratio < output_ratio:
            return (float(source_width), source_width / output_ratio)

    return (float(source_width), float(source_height))


def scale_factor(plan: OutputSizePlan) -> float:
    """Horizontal scale applied to the kept part (1.0: no rescaling)."""
    kept_width, _ = kept_source_extent(plan)
    return plan.output_width / kept_width


def _format_ratio(value: float, decimals: int = 2) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def _format_ratio_change(source_ratio: float, output_ratio: float) -> str:
    """
    "0,56 → 0,68". When two different ratios would look identical once
    rounded, more decimals are shown so the change stays visible
    ("0,563 → 0,560").
    """
    for decimals in (2, 3, 4):
        source_text = _format_ratio(source_ratio, decimals)
        output_text = _format_ratio(output_ratio, decimals)
        if source_text != output_text:
            break
    return f"{source_text} → {output_text}"


def _removal_text(removed_pixels: float, removed_fraction: float, side: str) -> str:
    """
    "retrait de 18 % de la hauteur". A removal below 1 % is never shown as
    "0 %": the approximate number of removed pixels is given instead.
    """
    if removed_fraction * 100 >= 1:
        return f"retrait de {removed_fraction * 100:.0f} % de la {side}"
    rounded = round(removed_pixels)
    if rounded == 0:
        return f"retrait de moins de 1 px de la {side}"
    prefix = "de" if abs(removed_pixels - rounded) < 1e-6 else "d'environ"
    return f"retrait {prefix} {rounded} px de la {side}, moins de 1 %"


def _crop_text(plan: OutputSizePlan) -> str:
    parts = []
    removed_width = plan.crop_left + plan.crop_right
    removed_height = plan.crop_top + plan.crop_bottom
    if removed_width:
        parts.append(
            f"{removed_width} px {_removed(removed_width)} en largeur "
            f"({plan.crop_left} à gauche, {plan.crop_right} à droite)"
        )
    if removed_height:
        parts.append(
            f"{removed_height} px {_removed(removed_height)} en hauteur "
            f"({plan.crop_top} en haut, {plan.crop_bottom} en bas)"
        )
    return " et ".join(parts)


def _removed(count: int) -> str:
    return "retiré" if count == 1 else "retirés"


def describe_plan(plan: OutputSizePlan) -> str:
    """
    The "planned output size" line shown before a generation. It states
    what will happen to the reference; a crop is never described as a
    rounding or as a resize.
    """
    size = f"{plan.output_width} × {plan.output_height}"
    source = f"{plan.source_width} × {plan.source_height}"
    head = f"Taille de sortie prévue : {size}"

    if plan.size_mode == SIZE_MODE_REFERENCE:
        if not plan.needs_pure_crop:
            return (
                f"{head} — taille de la référence ({source}), déjà multiple de 8, "
                "sans recadrage."
            )
        return (
            f"{head} — référence {source}, recadrage au multiple de 8 : "
            f"{_crop_text(plan)}, sans rééchantillonnage."
        )

    if plan.is_same_size_as_source:
        return f"{head} — taille identique à la référence ({source})."

    if plan.aspect_mode == ASPECT_MODE_STRETCH:
        source_ratio = plan.source_width / plan.source_height
        output_ratio = plan.output_width / plan.output_height
        text = f"{head} — référence {source} étirée"
        if abs(source_ratio - output_ratio) > 1e-9:
            text += f" (rapport {_format_ratio_change(source_ratio, output_ratio)})"
        text += _scale_suffix(scale_factor_for_stretch(plan))
        return text + "."

    kept_width, kept_height = kept_source_extent(plan)
    text = f"{head} — référence {source}"
    removed_width = 1.0 - kept_width / plan.source_width
    removed_height = 1.0 - kept_height / plan.source_height
    if removed_width > 1e-9:
        text += (
            " recadrée au centre ("
            f"{_removal_text(plan.source_width - kept_width, removed_width, 'largeur')})"
        )
    elif removed_height > 1e-9:
        text += (
            " recadrée au centre ("
            f"{_removal_text(plan.source_height - kept_height, removed_height, 'hauteur')})"
        )
    else:
        text += " mise à l'échelle sans recadrage"
    text += _scale_suffix(plan.output_width / kept_width)
    return text + "."


def scale_factor_for_stretch(plan: OutputSizePlan) -> float:
    """Mean linear scale of a stretch (horizontal and vertical factors differ)."""
    return ((plan.output_width / plan.source_width) * (plan.output_height / plan.source_height)) ** 0.5


def _scale_suffix(factor: float) -> str:
    if abs(factor - 1.0) < 0.005:
        return ""
    if factor > 1.0:
        return f", puis agrandie ×{_format_ratio(factor)}"
    return f", puis réduite ×{_format_ratio(factor)}"


def describe_reference_problems(width: int, height: int) -> str:
    """
    Explanation shown when the "reference size" mode is unavailable for a
    reference of this size ("" when it is available). The limits named here
    are limits of the interface, not a guarantee about video memory.
    """
    problems = reference_mode_problems(width, height)
    if not problems:
        return ""

    parts = [f"La référence mesure {width} × {height} px."]
    if REFERENCE_TOO_LARGE in problems:
        parts.append(
            f"Un de ses côtés dépasse {MAX_DIMENSION} px. {MAX_DIMENSION} px est une limite de "
            "l'interface : elle ne garantit pas qu'une taille inférieure tienne dans la "
            "mémoire vidéo (VRAM)."
        )
    if REFERENCE_TOO_SMALL in problems:
        parts.append(
            f"Un de ses côtés est inférieur à {MIN_DIMENSION} px (limite de l'interface)."
        )
    parts.append(
        "« Taille de la référence » est indisponible : choisissez une taille personnalisée. "
        "La référence sera adaptée à cette taille comme l'indique la ligne « Taille de sortie "
        "prévue », sans aucun redimensionnement silencieux."
    )
    return " ".join(parts)
