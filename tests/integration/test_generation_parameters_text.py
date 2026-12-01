"""
Mission 189 (EF-03): readable text of the generation parameters recorded
with an image. Pure formatting -- no widget, no file. Real
GenerationMetadata objects, including the shape of images recorded before
Mission 187 (no size choices, a recorded size that can differ from the
file).
"""

import unittest

from src.domain.generation_metadata import GenerationMetadata, GenerationReference
from src.ui.generation_parameters_text import (
    FILE_SIZE_UNAVAILABLE,
    NO_PARAMETERS,
    NOT_RECORDED,
    SIZE_DIFFERS,
    build_generation_parameters,
)

EXPECTED_LABELS = [
    "Dimensions du fichier",
    "Dimensions enregistrées dans les paramètres",
    "Taille demandée au moteur",
    "Mode de taille",
    "Proportions",
    "Moteur",
    "Checkpoint",
    "LoRA",
    "Force du LoRA",
    "Prompt",
    "Prompt négatif",
    "Seed",
    "Steps",
    "CFG",
    "Sampler",
    "Scheduler",
    "Image de référence (chemin enregistré)",
    "Force de la référence",
]


def _old_comfyui_metadata():
    # Shape of an image recorded before Mission 187: 512 × 512 recorded for
    # a 936 × 1672 file, no size choice, no requested size.
    return GenerationMetadata.from_dict({
        "engine": "comfyui",
        "prompt": "Kaëlya woman, close-up portrait",
        "negative_prompt": "text, watermark",
        "seed": 887855730,
        "width": 512,
        "height": 512,
        "steps": 30,
        "cfg": 5.0,
        "sampler_name": "dpmpp_2m",
        "scheduler": "karras",
        "checkpoint_name": "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors",
        "lora_name": "AIStudioToolkit/training_04.safetensors",
        "lora_strength": 1.0,
        "references": [{"path": r"J:\Projet essai é\images\Kaëlya Dia Identité (4).png", "role": "pose"}],
        "reference_strength": 0.75,
    })


class GenerationParametersTextTest(unittest.TestCase):

    def _values(self, view):
        return dict(view.rows)

    def test_all_fields_are_named_in_a_fixed_order(self):
        view = build_generation_parameters("a.png", (936, 1672), _old_comfyui_metadata())

        self.assertTrue(view.has_parameters)
        self.assertEqual([label for label, _ in view.rows], EXPECTED_LABELS)
        self.assertEqual(view.notice, "")

    def test_known_values_are_shown_with_interface_wording(self):
        values = self._values(build_generation_parameters("a.png", (936, 1672), _old_comfyui_metadata()))

        self.assertEqual(values["Moteur"], "ComfyUI")
        self.assertEqual(values["Checkpoint"], "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors")
        self.assertEqual(values["LoRA"], "AIStudioToolkit/training_04.safetensors")
        self.assertEqual(values["Force du LoRA"], "1,00")
        self.assertEqual(values["Seed"], "887855730")
        self.assertEqual(values["Steps"], "30")
        self.assertEqual(values["CFG"], "5,00")
        self.assertEqual(values["Sampler"], "dpmpp_2m")
        self.assertEqual(values["Scheduler"], "karras")
        self.assertEqual(
            values["Image de référence (chemin enregistré)"],
            r"J:\Projet essai é\images\Kaëlya Dia Identité (4).png (rôle : pose)",
        )
        self.assertEqual(values["Force de la référence"], "0,75")

    def test_file_size_and_recorded_size_are_separate_and_a_difference_is_stated(self):
        values = self._values(build_generation_parameters("a.png", (936, 1672), _old_comfyui_metadata()))

        self.assertEqual(values["Dimensions du fichier"], "936 × 1672 px")
        self.assertEqual(
            values["Dimensions enregistrées dans les paramètres"],
            f"512 × 512 px — {SIZE_DIFFERS}",
        )

    def test_matching_sizes_carry_no_warning(self):
        metadata = _old_comfyui_metadata()
        values = self._values(build_generation_parameters("a.png", (512, 512), metadata))

        self.assertEqual(values["Dimensions enregistrées dans les paramètres"], "512 × 512 px")

    def test_sizes_recorded_before_mission_187_are_not_recorded_choices(self):
        values = self._values(build_generation_parameters("a.png", (936, 1672), _old_comfyui_metadata()))

        self.assertEqual(values["Taille demandée au moteur"], NOT_RECORDED)
        self.assertEqual(values["Mode de taille"], NOT_RECORDED)
        self.assertEqual(values["Proportions"], NOT_RECORDED)

    def test_size_choices_recorded_since_mission_187_are_named(self):
        metadata = _old_comfyui_metadata()
        metadata.size_mode, metadata.aspect_mode = "custom", "stretch"
        metadata.requested_width, metadata.requested_height = 832, 1216
        metadata.width, metadata.height = 832, 1216

        values = self._values(build_generation_parameters("a.png", (832, 1216), metadata))

        self.assertEqual(values["Taille demandée au moteur"], "832 × 1216 px")
        self.assertEqual(values["Mode de taille"], "Taille personnalisée")
        self.assertEqual(values["Proportions"], "Étirer")

    def test_missing_values_are_never_guessed(self):
        metadata = GenerationMetadata()  # every field at its "absent" value

        values = self._values(build_generation_parameters("a.png", (64, 64), metadata))

        for label in (
            "Dimensions enregistrées dans les paramètres", "Taille demandée au moteur",
            "Mode de taille", "Proportions", "Moteur", "Checkpoint", "LoRA", "Force du LoRA",
            "Prompt", "Prompt négatif", "Seed", "Steps", "Sampler", "Scheduler",
            "Image de référence (chemin enregistré)", "Force de la référence",
        ):
            self.assertEqual(values[label], NOT_RECORDED, label)
        # An empty LoRA name is "not recorded", never "no LoRA".
        self.assertNotIn("aucun", values["LoRA"].lower())

    def test_a_cfg_of_zero_is_a_real_value(self):
        metadata = _old_comfyui_metadata()
        metadata.cfg = 0.0

        self.assertEqual(self._values(build_generation_parameters("a.png", None, metadata))["CFG"], "0,00")

    def test_a_seed_of_zero_is_a_real_value(self):
        metadata = _old_comfyui_metadata()
        metadata.seed = 0

        self.assertEqual(self._values(build_generation_parameters("a.png", None, metadata))["Seed"], "0")

    def test_a_missing_or_unreadable_file_never_borrows_the_recorded_size(self):
        values = self._values(build_generation_parameters("a.png", None, _old_comfyui_metadata()))

        self.assertEqual(values["Dimensions du fichier"], FILE_SIZE_UNAVAILABLE)
        # Recorded size stays what it is, with no comparison possible.
        self.assertEqual(values["Dimensions enregistrées dans les paramètres"], "512 × 512 px")

    def test_an_image_without_parameters_still_shows_the_file_size(self):
        view = build_generation_parameters("importée é.png", (941, 1672), None)

        self.assertFalse(view.has_parameters)
        self.assertEqual(view.rows, (("Dimensions du fichier", "941 × 1672 px"),))
        self.assertEqual(view.notice, NO_PARAMETERS)
        self.assertIn("941 × 1672 px", view.as_text())
        self.assertIn(NO_PARAMETERS, view.as_text())

    def test_an_image_without_parameters_and_without_file(self):
        view = build_generation_parameters("absente.png", None, None)

        self.assertEqual(dict(view.rows)["Dimensions du fichier"], FILE_SIZE_UNAVAILABLE)

    def test_unknown_or_badly_typed_values_are_shown_as_they_are(self):
        metadata = _old_comfyui_metadata()
        metadata.engine = "autre-moteur"
        metadata.width, metadata.height = "large", 512

        values = self._values(build_generation_parameters("a.png", (512, 512), metadata))

        self.assertEqual(values["Moteur"], "autre-moteur")
        self.assertEqual(
            values["Dimensions enregistrées dans les paramètres"],
            "large × 512 (valeur non reconnue)",
        )

    def test_several_references_are_numbered(self):
        metadata = _old_comfyui_metadata()
        metadata.references = [
            GenerationReference(path="a.png", role="pose"),
            GenerationReference(path="", role=""),
        ]

        values = self._values(build_generation_parameters("a.png", None, metadata))

        self.assertEqual(values["Image de référence (chemin enregistré) 1"], "a.png (rôle : pose)")
        self.assertEqual(
            values["Image de référence (chemin enregistré) 2"],
            f"{NOT_RECORDED} (rôle : {NOT_RECORDED})",
        )

    def test_copied_text_keeps_the_size_warning_and_the_not_recorded_mentions(self):
        text = build_generation_parameters("Kaëlya é.png", (936, 1672), _old_comfyui_metadata()).as_text()
        lines = text.split("\n")

        self.assertEqual(lines[0], "Paramètres de génération — Kaëlya é.png")
        self.assertEqual(lines[1], "Dimensions du fichier : 936 × 1672 px")
        self.assertEqual(
            lines[2],
            f"Dimensions enregistrées dans les paramètres : 512 × 512 px — {SIZE_DIFFERS}",
        )
        self.assertIn(f"Taille demandée au moteur : {NOT_RECORDED}", lines)
        self.assertIn("Prompt : Kaëlya woman, close-up portrait", lines)

    def test_the_metadata_object_is_left_untouched(self):
        metadata = _old_comfyui_metadata()
        before = metadata.to_dict()

        build_generation_parameters("a.png", (936, 1672), metadata).as_text()

        self.assertEqual(metadata.to_dict(), before)


if __name__ == "__main__":
    unittest.main()
