"""
Readable text for the generation parameters recorded with an image.

Pure formatting: no widget, no file access, no write. It receives what is
already known -- the file name, the size read from the file (None when the
file is missing or unreadable) and the recorded GenerationMetadata (None
for an image without generation provenance) -- and returns labelled lines
for the preview panel and the text copied by "Copier les réglages".

Rules:

* a missing value is shown as "non renseigné", never guessed (an empty
  LoRA name is not presented as "no LoRA");
* the size of the file and the size recorded in the parameters are two
  separate lines; a difference is stated, and the recorded size is never
  presented as the size of the file;
* a value outside the known shapes is shown as it is, never interpreted.
"""

from dataclasses import dataclass
from typing import Optional, Tuple

NOT_RECORDED = "non renseigné"
NO_PARAMETERS = "Aucune information de génération enregistrée pour cette image."
FILE_SIZE_UNAVAILABLE = "indisponibles (fichier introuvable ou illisible)"
SIZE_DIFFERS = "différentes des dimensions du fichier"
TITLE = "Paramètres de génération"

LABEL_FILE_SIZE = "Dimensions du fichier"
LABEL_RECORDED_SIZE = "Dimensions enregistrées dans les paramètres"
LABEL_REQUESTED_SIZE = "Taille demandée au moteur"
LABEL_SIZE_MODE = "Mode de taille"
LABEL_ASPECT_MODE = "Proportions"
LABEL_ENGINE = "Moteur"
LABEL_CHECKPOINT = "Checkpoint"
LABEL_LORA = "LoRA"
LABEL_LORA_STRENGTH = "Force du LoRA"
LABEL_PROMPT = "Prompt"
LABEL_NEGATIVE_PROMPT = "Prompt négatif"
LABEL_SEED = "Seed"
LABEL_STEPS = "Steps"
LABEL_CFG = "CFG"
LABEL_SAMPLER = "Sampler"
LABEL_SCHEDULER = "Scheduler"
LABEL_REFERENCE = "Image de référence (chemin enregistré)"
LABEL_REFERENCE_STRENGTH = "Force de la référence"

_ENGINE_LABELS = {"comfyui": "ComfyUI", "forge": "Forge"}
_SIZE_MODE_LABELS = {"reference": "Taille de la référence", "custom": "Taille personnalisée"}
_ASPECT_MODE_LABELS = {"crop": "Recadrer au centre", "stretch": "Étirer"}


@dataclass(frozen=True)
class GenerationParametersView:
    """
    What the preview panel shows. rows: (label, value) pairs, always
    starting with the size of the file. notice: a sentence shown instead
    of the parameters ("" when there are parameters).
    """

    file_name: str
    rows: Tuple[Tuple[str, str], ...]
    has_parameters: bool
    notice: str = ""

    def as_text(self) -> str:
        lines = [f"{TITLE} — {self.file_name}"]
        lines.extend(f"{label} : {value}" for label, value in self.rows)
        if self.notice:
            lines.append(self.notice)
        return "\n".join(lines)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive_int(value) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _size_text(width, height) -> str:
    """'L × H px'; both absent (0 or None) gives 'non renseigné'."""
    valid_width, valid_height = _positive_int(width), _positive_int(height)
    if valid_width is not None and valid_height is not None:
        return f"{valid_width} × {valid_height} px"
    if width in (0, None) and height in (0, None):
        return NOT_RECORDED
    return f"{width} × {height} (valeur non reconnue)"


def _text(value) -> str:
    if value is None or (isinstance(value, str) and value == ""):
        return NOT_RECORDED
    return str(value)


def _choice_text(value, labels) -> str:
    if value is None or value == "":
        return NOT_RECORDED
    return labels.get(value, str(value))


def _decimal(value) -> str:
    if value is None:
        return NOT_RECORDED
    if _is_number(value):
        return f"{value:.2f}".replace(".", ",")
    return str(value)


def _whole(value, absent) -> str:
    if value is None or value == absent:
        return NOT_RECORDED
    return str(value)


def _file_size_text(file_size) -> str:
    if file_size is None:
        return FILE_SIZE_UNAVAILABLE
    return f"{file_size[0]} × {file_size[1]} px"


def build_generation_parameters(
    file_name: str,
    file_size: Optional[Tuple[int, int]],
    metadata,
) -> GenerationParametersView:
    """
    metadata: the image's GenerationMetadata, or None for an image without
    generation provenance. file_size: (width, height) read from the file,
    or None when the file is missing or unreadable.
    """
    file_row = (LABEL_FILE_SIZE, _file_size_text(file_size))

    if metadata is None:
        return GenerationParametersView(
            file_name=file_name,
            rows=(file_row,),
            has_parameters=False,
            notice=NO_PARAMETERS,
        )

    recorded = _size_text(metadata.width, metadata.height)
    recorded_pair = (_positive_int(metadata.width), _positive_int(metadata.height))
    if (
        file_size is not None
        and None not in recorded_pair
        and tuple(file_size) != recorded_pair
    ):
        recorded = f"{recorded} — {SIZE_DIFFERS}"

    rows = [
        file_row,
        (LABEL_RECORDED_SIZE, recorded),
        (LABEL_REQUESTED_SIZE, _size_text(metadata.requested_width, metadata.requested_height)),
        (LABEL_SIZE_MODE, _choice_text(metadata.size_mode, _SIZE_MODE_LABELS)),
        (LABEL_ASPECT_MODE, _choice_text(metadata.aspect_mode, _ASPECT_MODE_LABELS)),
        (LABEL_ENGINE, _choice_text(metadata.engine, _ENGINE_LABELS)),
        (LABEL_CHECKPOINT, _text(metadata.checkpoint_name)),
        (LABEL_LORA, _text(metadata.lora_name)),
        (LABEL_LORA_STRENGTH, _decimal(metadata.lora_strength)),
        (LABEL_PROMPT, _text(metadata.prompt)),
        (LABEL_NEGATIVE_PROMPT, _text(metadata.negative_prompt)),
        (LABEL_SEED, _whole(metadata.seed, -1)),
        (LABEL_STEPS, _whole(metadata.steps, 0)),
        (LABEL_CFG, _decimal(metadata.cfg)),
        (LABEL_SAMPLER, _text(metadata.sampler_name)),
        (LABEL_SCHEDULER, _text(metadata.scheduler)),
    ]

    references = list(metadata.references or [])
    if not references:
        rows.append((LABEL_REFERENCE, NOT_RECORDED))
        rows.append((LABEL_REFERENCE_STRENGTH, NOT_RECORDED))
    else:
        for index, reference in enumerate(references, start=1):
            label = LABEL_REFERENCE if len(references) == 1 else f"{LABEL_REFERENCE} {index}"
            path = _text(getattr(reference, "path", None))
            role = _text(getattr(reference, "role", None))
            rows.append((label, f"{path} (rôle : {role})"))
        rows.append((LABEL_REFERENCE_STRENGTH, _decimal(metadata.reference_strength)))

    return GenerationParametersView(
        file_name=file_name,
        rows=tuple(rows),
        has_parameters=True,
    )
