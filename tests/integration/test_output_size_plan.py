"""
Coverage for the output size of an image-to-image generation that uses a
reference image:

* src/engines/output_size_plan.py -- the pure size/adaptation rules and the
  texts shown to the user (no I/O at all);
* src/engines/reference_image.py -- reading the oriented size of a real
  image file and producing the in-memory pure crop sent to Forge, with real
  files and real pixels (EXIF rotations and mirrors included).
"""

import hashlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from src.domain import generation_metadata as domain_metadata
from src.engines import output_size_plan as plan_module
from src.engines.output_size_plan import (
    ASPECT_MODE_CROP,
    ASPECT_MODE_STRETCH,
    OutputSizeError,
    SIZE_MODE_CUSTOM,
    SIZE_MODE_REFERENCE,
    build_output_plan,
    describe_plan,
    describe_reference_problems,
    kept_source_extent,
    plan_custom_size,
    plan_reference_mode,
    reference_mode_problems,
    scale_factor,
    validate_custom_size,
)
from src.engines.reference_image import (
    ReferenceImageError,
    prepare_reference_bytes,
    read_oriented_size,
)


class ReferenceModePlanTest(unittest.TestCase):

    def test_941_by_1672_is_cropped_to_936_by_1672_not_resized(self):
        plan = plan_reference_mode(941, 1672)

        self.assertEqual((plan.output_width, plan.output_height), (936, 1672))
        # 5 columns are removed: 2 on the left, 3 on the right; nothing vertical.
        self.assertEqual(
            (plan.crop_left, plan.crop_right, plan.crop_top, plan.crop_bottom), (2, 3, 0, 0)
        )
        self.assertTrue(plan.needs_pure_crop)
        self.assertEqual(plan.size_mode, SIZE_MODE_REFERENCE)
        self.assertEqual(plan.aspect_mode, "")

    def test_a_pure_crop_keeps_the_scale_of_the_remaining_pixels(self):
        # The defining difference with a resize: the kept part is exactly as
        # wide as the output, so nothing is rescaled.
        plan = plan_reference_mode(941, 1672)

        self.assertEqual(kept_source_extent(plan), (936.0, 1672.0))
        self.assertEqual(scale_factor(plan), 1.0)

    def test_an_already_aligned_reference_is_left_untouched(self):
        plan = plan_reference_mode(1024, 1536)

        self.assertEqual((plan.output_width, plan.output_height), (1024, 1536))
        self.assertFalse(plan.needs_pure_crop)
        self.assertTrue(plan.is_same_size_as_source)

    def test_both_axes_not_aligned(self):
        plan = plan_reference_mode(941, 1673)

        self.assertEqual((plan.output_width, plan.output_height), (936, 1672))
        self.assertEqual((plan.crop_left, plan.crop_right), (2, 3))
        self.assertEqual((plan.crop_top, plan.crop_bottom), (0, 1))

    def test_every_remainder_is_split_with_the_smaller_part_first(self):
        for remainder in range(8):
            with self.subTest(remainder=remainder):
                plan = plan_reference_mode(1000 + remainder - (1000 % 8), 1024)
                self.assertEqual(plan.crop_left + plan.crop_right, remainder)
                self.assertEqual(plan.crop_left, remainder // 2)
                self.assertGreaterEqual(plan.crop_right, plan.crop_left)
                self.assertEqual(plan.output_width % 8, 0)

    def test_interface_limits_are_inclusive(self):
        self.assertEqual(plan_reference_mode(64, 64).output_width, 64)
        self.assertEqual(plan_reference_mode(71, 64).output_width, 64)
        self.assertEqual(plan_reference_mode(2048, 2048).output_height, 2048)

    def test_below_the_minimum_and_above_the_maximum_are_refused(self):
        for size in ((63, 512), (512, 63), (2049, 512), (512, 2049), (40, 4000)):
            with self.subTest(size=size):
                with self.assertRaises(OutputSizeError):
                    plan_reference_mode(*size)

    def test_invalid_source_sizes_are_refused(self):
        for size in ((0, 512), (512, 0), (-1, 512), (True, 512), (512.5, 512)):
            with self.subTest(size=size):
                with self.assertRaises(OutputSizeError):
                    plan_reference_mode(*size)

    def test_problems_name_each_reason(self):
        self.assertEqual(reference_mode_problems(512, 512), ())
        self.assertEqual(reference_mode_problems(63, 512), ("too_small",))
        self.assertEqual(reference_mode_problems(2049, 512), ("too_large",))
        self.assertEqual(reference_mode_problems(40, 4000), ("too_small", "too_large"))


class CustomSizePlanTest(unittest.TestCase):

    def test_custom_plan_keeps_the_requested_size_and_the_aspect_mode(self):
        plan = plan_custom_size(941, 1672, 832, 1216, ASPECT_MODE_CROP)

        self.assertEqual(plan.size_mode, SIZE_MODE_CUSTOM)
        self.assertEqual(plan.aspect_mode, ASPECT_MODE_CROP)
        self.assertEqual((plan.output_width, plan.output_height), (832, 1216))
        self.assertFalse(plan.needs_pure_crop)

    def test_crop_keeps_the_middle_with_the_requested_proportions(self):
        # A tall reference asked as 832 x 1216 (wider proportions): the
        # width is kept whole, the height is cropped around the centre.
        plan = plan_custom_size(941, 1672, 832, 1216, ASPECT_MODE_CROP)
        kept_width, kept_height = kept_source_extent(plan)

        self.assertAlmostEqual(kept_width, 941.0)
        self.assertAlmostEqual(kept_height, 941 * 1216 / 832)
        self.assertAlmostEqual(kept_width / kept_height, 832 / 1216)

    def test_crop_of_a_wide_reference_removes_width(self):
        plan = plan_custom_size(2000, 1000, 512, 512, ASPECT_MODE_CROP)
        kept_width, kept_height = kept_source_extent(plan)

        self.assertAlmostEqual(kept_height, 1000.0)
        self.assertAlmostEqual(kept_width, 1000.0)

    def test_stretch_keeps_the_whole_reference(self):
        plan = plan_custom_size(941, 1672, 832, 1216, ASPECT_MODE_STRETCH)

        self.assertEqual(kept_source_extent(plan), (941.0, 1672.0))

    def test_same_proportions_crop_removes_nothing(self):
        plan = plan_custom_size(1000, 500, 512, 256, ASPECT_MODE_CROP)

        self.assertEqual(kept_source_extent(plan), (1000.0, 500.0))
        self.assertAlmostEqual(scale_factor(plan), 0.512)

    def test_a_small_readable_reference_can_be_used_with_an_explicit_adaptation(self):
        # Below the 64 px minimum the reference mode is unavailable, but
        # the reference itself is perfectly usable at a custom size.
        plan = plan_custom_size(48, 640, 512, 512, ASPECT_MODE_CROP)

        self.assertEqual((plan.source_width, plan.source_height), (48, 640))
        self.assertGreater(scale_factor(plan), 1.0)
        self.assertIn("agrandie", describe_plan(plan))

    def test_a_very_large_reference_can_be_used_with_a_custom_size(self):
        plan = plan_custom_size(4000, 6000, 512, 768, ASPECT_MODE_CROP)

        self.assertLess(scale_factor(plan), 1.0)
        self.assertIn("réduite", describe_plan(plan))

    def test_invalid_custom_sizes_are_refused(self):
        invalid = (
            (60, 512), (512, 60), (2056, 512), (512, 2056),
            (100, 512), (512, 100), (512.0, 512), ("512", 512), (True, 512), (None, 512),
        )
        for width, height in invalid:
            with self.subTest(width=width, height=height):
                with self.assertRaises(OutputSizeError):
                    validate_custom_size(width, height)

    def test_limits_of_the_interface_are_accepted(self):
        validate_custom_size(64, 64)
        validate_custom_size(2048, 2048)

    def test_unknown_modes_are_refused(self):
        with self.assertRaises(OutputSizeError):
            plan_custom_size(512, 512, 512, 512, "fill")
        with self.assertRaises(OutputSizeError):
            build_output_plan((512, 512), "automatic")
        with self.assertRaises(OutputSizeError):
            build_output_plan((512, 512), SIZE_MODE_CUSTOM, custom_size=None)

    def test_build_output_plan_dispatches_on_the_size_mode(self):
        reference_plan = build_output_plan((941, 1672), SIZE_MODE_REFERENCE)
        custom_plan = build_output_plan(
            (941, 1672), SIZE_MODE_CUSTOM, ASPECT_MODE_STRETCH, (512, 512)
        )

        self.assertEqual((reference_plan.output_width, reference_plan.output_height), (936, 1672))
        self.assertEqual(custom_plan.aspect_mode, ASPECT_MODE_STRETCH)
        self.assertEqual((custom_plan.output_width, custom_plan.output_height), (512, 512))


class PlanDescriptionTest(unittest.TestCase):

    def test_reference_crop_is_described_as_a_crop_never_as_a_rounding_or_resize(self):
        text = describe_plan(plan_reference_mode(941, 1672))

        self.assertIn("Taille de sortie prévue : 936 × 1672", text)
        self.assertIn("recadrage au multiple de 8", text)
        self.assertIn("5 px retirés en largeur (2 à gauche, 3 à droite)", text)
        self.assertIn("sans rééchantillonnage", text)
        for forbidden in ("arrondi", "redimensionn", "réduite", "agrandie", "recadrée de"):
            self.assertNotIn(forbidden, text)

    def test_both_axes_crop_text_names_both(self):
        text = describe_plan(plan_reference_mode(941, 1673))

        self.assertIn("recadrage au multiple de 8", text)
        self.assertIn("5 px retirés en largeur (2 à gauche, 3 à droite)", text)
        self.assertIn("1 px retiré en hauteur (0 en haut, 1 en bas)", text)

    def test_aligned_reference_text_states_no_crop(self):
        text = describe_plan(plan_reference_mode(1024, 1536))

        self.assertIn("1024 × 1536", text)
        self.assertIn("déjà multiple de 8", text)
        self.assertIn("sans recadrage", text)

    def test_custom_crop_text_states_the_share_removed_and_the_scale(self):
        text = describe_plan(plan_custom_size(941, 1672, 832, 1216, ASPECT_MODE_CROP))

        self.assertIn("Taille de sortie prévue : 832 × 1216", text)
        self.assertIn("référence 941 × 1672", text)
        self.assertIn("recadrée au centre (retrait de 18 % de la hauteur)", text)
        self.assertIn("réduite ×0,88", text)

    def test_custom_stretch_text_states_the_distortion(self):
        text = describe_plan(plan_custom_size(941, 1672, 832, 1216, ASPECT_MODE_STRETCH))

        self.assertIn("étirée", text)
        self.assertIn("rapport 0,56 → 0,68", text)

    def test_small_custom_crop_is_never_shown_as_zero_percent(self):
        plan = plan_custom_size(941, 1672, 944, 1672, ASPECT_MODE_CROP)
        text = describe_plan(plan)

        self.assertEqual((plan.output_width, plan.output_height), (944, 1672))
        self.assertIn("recadrée au centre (retrait d'environ 5 px de la hauteur, moins de 1 %)", text)
        self.assertNotIn("0 %", text)

    def test_exact_small_custom_crop_states_the_exact_pixel_count(self):
        text = describe_plan(plan_custom_size(941, 1672, 936, 1672, ASPECT_MODE_CROP))

        self.assertIn("recadrée au centre (retrait de 5 px de la largeur, moins de 1 %)", text)

    def test_sub_pixel_custom_crop_says_less_than_one_pixel(self):
        text = describe_plan(plan_custom_size(1000, 1008, 1016, 1024, ASPECT_MODE_CROP))

        self.assertIn("recadrée au centre (retrait de moins de 1 px de la hauteur)", text)
        self.assertNotIn("0 %", text)

    def test_stretch_ratios_that_round_alike_are_shown_with_more_decimals(self):
        plan = plan_custom_size(941, 1672, 936, 1672, ASPECT_MODE_STRETCH)
        text = describe_plan(plan)

        self.assertEqual((plan.output_width, plan.output_height), (936, 1672))
        self.assertIn("rapport 0,563 → 0,560", text)
        self.assertNotIn("0,56 → 0,56", text)

    def test_identical_custom_size_is_said_to_be_identical(self):
        text = describe_plan(plan_custom_size(512, 768, 512, 768, ASPECT_MODE_CROP))

        self.assertIn("taille identique à la référence", text)

    def test_problem_text_presents_the_limit_as_a_limit_of_the_interface(self):
        text = describe_reference_problems(4000, 6000)

        self.assertIn("4000 × 6000", text)
        self.assertIn("2048 px est une limite de l'interface", text)
        self.assertIn("VRAM", text)
        self.assertIn("ne garantit pas", text)
        self.assertIn("sans aucun redimensionnement silencieux", text)

    def test_small_problem_text(self):
        text = describe_reference_problems(48, 640)

        self.assertIn("inférieur à 64 px", text)
        self.assertIn("taille personnalisée", text)

    def test_no_problem_means_empty_text(self):
        self.assertEqual(describe_reference_problems(941, 1672), "")


class DomainConstantsStayInSyncTest(unittest.TestCase):

    def test_size_and_aspect_mode_strings_match_the_domain_ones(self):
        self.assertEqual(plan_module.SIZE_MODE_REFERENCE, domain_metadata.SIZE_MODE_REFERENCE)
        self.assertEqual(plan_module.SIZE_MODE_CUSTOM, domain_metadata.SIZE_MODE_CUSTOM)
        self.assertEqual(plan_module.ASPECT_MODE_CROP, domain_metadata.ASPECT_MODE_CROP)
        self.assertEqual(plan_module.ASPECT_MODE_STRETCH, domain_metadata.ASPECT_MODE_STRETCH)


# --- real files, real pixels -------------------------------------------------

EXIF_ORIENTATION_TAG = 0x0112


def _displayed_position(orientation, stored_x, stored_y, displayed_width, displayed_height):
    """
    Where a pixel of the STORED image lands in the DISPLAYED image, from the
    EXIF specification's own wording of the 8 orientations (where the 0th
    row and 0th column of the stored image sit when the picture is shown
    correctly). Deliberately written without Pillow's transpose table, so
    the tests do not check Pillow against itself.
    """
    W, H = displayed_width, displayed_height
    return {
        1: (stored_x, stored_y),
        2: (W - 1 - stored_x, stored_y),
        3: (W - 1 - stored_x, H - 1 - stored_y),
        4: (stored_x, H - 1 - stored_y),
        5: (stored_y, stored_x),
        6: (W - 1 - stored_y, stored_x),
        7: (W - 1 - stored_y, H - 1 - stored_x),
        8: (stored_y, H - 1 - stored_x),
    }[orientation]


def _displayed_image(width, height):
    """An image whose every pixel is unique: colour = its own coordinates."""
    image = Image.new("RGB", (width, height))
    for y in range(height):
        for x in range(width):
            image.putpixel((x, y), (x, y, (x * 7 + y * 13) % 256))
    return image


def _stored_png_with_orientation(path, displayed, orientation):
    """
    Writes the file as a camera would: pixels stored in the sensor layout,
    EXIF orientation tag asking to be shown as `displayed`.
    """
    width, height = displayed.size
    swapped = orientation in (5, 6, 7, 8)
    stored_size = (height, width) if swapped else (width, height)
    stored = Image.new("RGB", stored_size)
    for stored_y in range(stored_size[1]):
        for stored_x in range(stored_size[0]):
            x, y = _displayed_position(orientation, stored_x, stored_y, width, height)
            stored.putpixel((stored_x, stored_y), displayed.getpixel((x, y)))

    exif = Image.Exif()
    exif[EXIF_ORIENTATION_TAG] = orientation
    stored.save(path, format="PNG", exif=exif)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ReadOrientedSizeTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    def test_plain_png(self):
        path = self.tmp_dir / "plain.png"
        Image.new("RGB", (941, 1672)).save(path)

        self.assertEqual(read_oriented_size(path), (941, 1672))

    def test_the_eight_orientations_report_the_displayed_size(self):
        displayed = _displayed_image(69, 75)
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                path = self.tmp_dir / f"o{orientation}.png"
                _stored_png_with_orientation(path, displayed, orientation)

                self.assertEqual(read_oriented_size(path), (69, 75))

    def test_unreadable_file_raises_a_clear_error(self):
        path = self.tmp_dir / "not-an-image.png"
        path.write_bytes(b"this is not an image")

        with self.assertRaises(ReferenceImageError) as caught:
            read_oriented_size(path)
        self.assertIn("not-an-image.png", str(caught.exception))

    def test_missing_file_raises_a_clear_error(self):
        with self.assertRaises(ReferenceImageError):
            read_oriented_size(self.tmp_dir / "missing.png")

    def test_truncated_file_is_reported_as_unreadable(self):
        good = self.tmp_dir / "good.png"
        buffer = io.BytesIO()
        _displayed_image(80, 80).save(buffer, format="PNG")
        data = buffer.getvalue()
        good.write_bytes(data[: len(data) // 2])

        with self.assertRaises(ReferenceImageError):
            read_oriented_size(good)

    def test_reading_never_modifies_the_file(self):
        path = self.tmp_dir / "keep.png"
        _stored_png_with_orientation(path, _displayed_image(69, 75), 6)
        before = (_sha256(path), path.stat().st_mtime_ns)

        read_oriented_size(path)

        self.assertEqual((_sha256(path), path.stat().st_mtime_ns), before)


class PrepareReferenceBytesTest(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    def _decode(self, data):
        image = Image.open(io.BytesIO(data))
        image.load()
        return image

    def test_pure_crop_matches_the_expected_pixels_for_each_orientation_and_mirror(self):
        # 69 x 75 displayed: both axes need a crop (remainders 5 and 3).
        displayed = _displayed_image(69, 75)
        plan = plan_reference_mode(69, 75)
        self.assertEqual(
            (plan.crop_left, plan.crop_right, plan.crop_top, plan.crop_bottom), (2, 3, 1, 2)
        )
        expected = displayed.crop((2, 1, 69 - 3, 75 - 2))

        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                path = self.tmp_dir / f"o{orientation}.png"
                _stored_png_with_orientation(path, displayed, orientation)

                prepared = self._decode(prepare_reference_bytes(path, plan))

                self.assertEqual(prepared.size, (64, 72))
                self.assertEqual(prepared.mode, expected.mode)
                self.assertEqual(prepared.tobytes(), expected.tobytes())

    def test_orientation_is_applied_exactly_once_the_copy_carries_no_orientation(self):
        displayed = _displayed_image(69, 75)
        plan = plan_reference_mode(69, 75)

        for orientation in range(2, 9):
            with self.subTest(orientation=orientation):
                path = self.tmp_dir / f"o{orientation}.png"
                _stored_png_with_orientation(path, displayed, orientation)

                prepared = self._decode(prepare_reference_bytes(path, plan))

                self.assertIsNone(prepared.getexif().get(EXIF_ORIENTATION_TAG))
                # What an engine would see after applying the orientation of
                # the copy: unchanged, since there is none left.
                self.assertEqual(read_oriented_size_from_image(prepared), (64, 72))

    def test_original_file_is_never_modified(self):
        displayed = _displayed_image(69, 75)
        path = self.tmp_dir / "ref.png"
        _stored_png_with_orientation(path, displayed, 6)
        before = (_sha256(path), path.stat().st_mtime_ns, path.stat().st_size)

        prepare_reference_bytes(path, plan_reference_mode(69, 75))

        self.assertEqual((_sha256(path), path.stat().st_mtime_ns, path.stat().st_size), before)
        self.assertEqual(sorted(p.name for p in self.tmp_dir.iterdir()), ["ref.png"])

    def test_aligned_reference_is_sent_as_the_untouched_original_bytes(self):
        path = self.tmp_dir / "aligned.png"
        _stored_png_with_orientation(path, _displayed_image(64, 72), 6)
        plan = plan_reference_mode(64, 72)

        self.assertFalse(plan.needs_pure_crop)
        # Same bytes, orientation tag included: the engine applies it once.
        self.assertEqual(prepare_reference_bytes(path, plan), path.read_bytes())

    def test_custom_size_is_sent_as_the_untouched_original_bytes(self):
        path = self.tmp_dir / "custom.png"
        _stored_png_with_orientation(path, _displayed_image(69, 75), 8)

        for aspect in (ASPECT_MODE_CROP, ASPECT_MODE_STRETCH):
            with self.subTest(aspect=aspect):
                plan = plan_custom_size(69, 75, 512, 512, aspect)
                self.assertEqual(prepare_reference_bytes(path, plan), path.read_bytes())

    def test_a_reference_that_changed_since_the_plan_is_refused(self):
        path = self.tmp_dir / "changed.png"
        _displayed_image(69, 75).save(path)
        plan = plan_reference_mode(69, 75)

        _displayed_image(70, 75).save(path)

        with self.assertRaises(ReferenceImageError) as caught:
            prepare_reference_bytes(path, plan)
        self.assertIn("a changé", str(caught.exception))

    def test_unreadable_and_missing_files_raise_a_clear_error(self):
        plan = plan_reference_mode(69, 75)
        broken = self.tmp_dir / "broken.png"
        broken.write_bytes(b"not an image")

        with self.assertRaises(ReferenceImageError):
            prepare_reference_bytes(broken, plan)
        with self.assertRaises(ReferenceImageError):
            prepare_reference_bytes(self.tmp_dir / "missing.png", plan)

    def test_non_png_native_mode_is_converted_so_the_copy_can_be_encoded(self):
        path = self.tmp_dir / "cmyk.jpg"
        Image.new("CMYK", (69, 75), (10, 20, 30, 40)).save(path, format="JPEG")

        prepared = self._decode(prepare_reference_bytes(path, plan_reference_mode(69, 75)))

        self.assertEqual(prepared.size, (64, 72))
        self.assertEqual(prepared.mode, "RGB")

    def test_alpha_channel_is_kept_for_the_engine_to_flatten(self):
        path = self.tmp_dir / "alpha.png"
        Image.new("RGBA", (69, 75), (1, 2, 3, 77)).save(path)

        prepared = self._decode(prepare_reference_bytes(path, plan_reference_mode(69, 75)))

        self.assertEqual(prepared.mode, "RGBA")
        self.assertEqual(prepared.getpixel((0, 0)), (1, 2, 3, 77))


def read_oriented_size_from_image(image):
    """Size after orientation of an already opened image (test helper)."""
    orientation = image.getexif().get(EXIF_ORIENTATION_TAG)
    width, height = image.size
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


if __name__ == "__main__":
    unittest.main()
