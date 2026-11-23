from dataclasses import dataclass, field
from typing import Optional


@dataclass
class GenerationReference:
    """
    Mirrors the shape of generation_manager.Reference (path, role) without
    importing it — that class lives in src/managers/, and Domain must
    never depend on a Manager (Dependency Rule).

    `path` is historical provenance only: it records which file was used
    as a reference at the moment this generation ran. It is never
    revalidated, never resolved back to an Image/Dataset id (the source
    snapshot carries no such stable identifier), and nothing guarantees
    the file still exists at this path later. This is not a basis for
    Replay/regeneration.
    """

    path: str = ""
    role: str = ""

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "role": self.role,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GenerationReference":
        return cls(
            path=data.get("path", ""),
            role=data.get("role", ""),
        )


# Output-size choices kept with a generated image. Plain strings, so a
# project.json stays readable and hand-editable.
#
# size_mode: how the output size was decided when a reference image was in
# use. "" means no such choice applies (generation without a reference, or
# an image recorded before this information existed).
SIZE_MODE_NONE = ""
SIZE_MODE_REFERENCE = "reference"
SIZE_MODE_CUSTOM = "custom"
SIZE_MODES = (SIZE_MODE_NONE, SIZE_MODE_REFERENCE, SIZE_MODE_CUSTOM)

# aspect_mode: how a reference whose proportions differ from the requested
# size was adapted. Only meaningful for size_mode == "custom"; "" otherwise.
ASPECT_MODE_NONE = ""
ASPECT_MODE_CROP = "crop"
ASPECT_MODE_STRETCH = "stretch"
ASPECT_MODES = (ASPECT_MODE_NONE, ASPECT_MODE_CROP, ASPECT_MODE_STRETCH)


def _choice(value, allowed, default):
    # A hand-edited project.json may hold anything: only a known string
    # is kept, everything else falls back to the "not recorded" value.
    return value if isinstance(value, str) and value in allowed else default


def _non_negative_int(value) -> int:
    # bool is an int subclass but is never a valid pixel count.
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


@dataclass
class GenerationMetadata:
    """
    The generation parameters that actually produced one accepted Image,
    captured once from InferencePage's immutable per-generation snapshot
    (_PendingGenerationRequest) -- never rebuilt from live widget state.
    Image.generation_metadata is None for any image with no generation
    provenance (manually imported, or generated before this field
    existed) -- no field here is ever invented for such an image.

    Output size. width/height are the pixel size of the image file as it
    was received from the engine; 0 means "unknown", never a guess. Images
    recorded before requested_width/requested_height existed hold in
    width/height the value asked of the size fields, which is not always
    the size of the file (a reference-driven generation could differ);
    they are never corrected retroactively.

    requested_width/requested_height are the size actually asked of the
    engine (the size derived from the reference, the custom size, or the
    width/height fields for a generation without a reference); 0 means
    "not recorded". A difference with width/height stays traceable.

    size_mode and aspect_mode keep the size choices made for a generation
    that used a reference ("reference"/"custom", then "crop"/"stretch" for
    a custom size only); both are "" when they do not apply and for older
    images. They record choices; on their own they do not guarantee that
    a generation can be replayed identically.
    """

    engine: str = ""
    prompt: str = ""
    negative_prompt: str = ""
    seed: int = -1
    width: int = 0
    height: int = 0
    steps: int = 0
    cfg: float = 0.0
    sampler_name: str = ""
    scheduler: str = ""
    checkpoint_name: Optional[str] = None
    lora_name: str = ""
    lora_strength: Optional[float] = None
    references: list = field(default_factory=list)
    reference_strength: float = 0.0
    size_mode: str = SIZE_MODE_NONE
    aspect_mode: str = ASPECT_MODE_NONE
    requested_width: int = 0
    requested_height: int = 0

    def to_dict(self) -> dict:
        return {
            "engine": self.engine,
            "prompt": self.prompt,
            "negative_prompt": self.negative_prompt,
            "seed": self.seed,
            "width": self.width,
            "height": self.height,
            "steps": self.steps,
            "cfg": self.cfg,
            "sampler_name": self.sampler_name,
            "scheduler": self.scheduler,
            "checkpoint_name": self.checkpoint_name,
            "lora_name": self.lora_name,
            "lora_strength": self.lora_strength,
            "references": [reference.to_dict() for reference in self.references],
            "reference_strength": self.reference_strength,
            "size_mode": self.size_mode,
            "aspect_mode": self.aspect_mode,
            "requested_width": self.requested_width,
            "requested_height": self.requested_height,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GenerationMetadata":
        raw_references = data.get("references")
        references = (
            [
                GenerationReference.from_dict(entry)
                for entry in raw_references
                if isinstance(entry, dict)
            ]
            if isinstance(raw_references, list)
            else []
        )

        return cls(
            engine=data.get("engine", ""),
            prompt=data.get("prompt", ""),
            negative_prompt=data.get("negative_prompt", ""),
            seed=data.get("seed", -1),
            width=data.get("width", 0),
            height=data.get("height", 0),
            steps=data.get("steps", 0),
            cfg=data.get("cfg", 0.0),
            sampler_name=data.get("sampler_name", ""),
            scheduler=data.get("scheduler", ""),
            checkpoint_name=data.get("checkpoint_name"),
            lora_name=data.get("lora_name", ""),
            lora_strength=data.get("lora_strength"),
            references=references,
            reference_strength=data.get("reference_strength", 0.0),
            size_mode=_choice(data.get("size_mode"), SIZE_MODES, SIZE_MODE_NONE),
            aspect_mode=_choice(data.get("aspect_mode"), ASPECT_MODES, ASPECT_MODE_NONE),
            requested_width=_non_negative_int(data.get("requested_width")),
            requested_height=_non_negative_int(data.get("requested_height")),
        )
