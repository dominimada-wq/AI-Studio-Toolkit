"""
Coverage for src/engines/comfyui_engine.py — ComfyUIEngine's generic
ComfyUI protocol contract (submit/wait_for_result/download_output/
upload_image, the last added Mission 021), its generate_image()
convenience method (extended Mission 023 to choose between the
txt2img/img2img graphs in src/engines/workflows/), and the
architectural properties required by Mission 012 (no Domain import, no
provider-specific knowledge in the generic contract). Entirely mocked:
no network access, no real ComfyUI instance, no GPU.
"""

import inspect
import io
import json
import re
import shutil
import socket
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from src.engines import comfyui_engine
from src.engines.comfyui_engine import (
    ComfyUIEngine,
    ComfyUIEngineError,
    build_img2img_workflow,
    build_txt2img_workflow,
)
from src.engines.output_size_plan import plan_custom_size, plan_reference_mode

# download_output() names the local file itself: a random hexadecimal
# identifier plus an extension taken from the bytes' signature (png when
# none matches, as for the placeholder bytes used below) - never the
# filename the server reported.
_LOCAL_PNG_NAME = re.compile(r"^[0-9a-f]{32}\.png$")


class _FakeResponse:
    """Minimal stand-in for the object urllib.request.urlopen() returns."""

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self._body


def _http_error(status: int, body: dict):
    return urllib.error.HTTPError(
        url="http://127.0.0.1:8188/prompt",
        code=status,
        msg="error",
        hdrs=None,
        fp=io.BytesIO(json.dumps(body).encode("utf-8")),
    )


class ComfyUIEngineSubmitTest(unittest.TestCase):

    def setUp(self):
        self.engine = ComfyUIEngine()

    @patch("urllib.request.urlopen")
    def test_submit_returns_prompt_id_on_success(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )

        prompt_id = self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        self.assertEqual(prompt_id, "abc-123")

        # The request actually sent must carry the exact body ComfyUI's
        # /prompt endpoint expects: {"prompt": <workflow>, "client_id": ...}.
        sent_request = mock_urlopen.call_args[0][0]
        sent_body = json.loads(sent_request.data.decode("utf-8"))
        self.assertEqual(sent_body["client_id"], "client-1")
        self.assertEqual(sent_body["prompt"], {"1": {"class_type": "Foo", "inputs": {}}})
        self.assertTrue(sent_request.full_url.endswith("/prompt"))

    @patch("urllib.request.urlopen")
    def test_submit_does_not_mutate_the_workflow_it_is_given(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        workflow = {
            "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "whatever.safetensors"}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a fox"}},
        }
        original = json.loads(json.dumps(workflow))  # deep copy, independent of the object below

        self.engine.submit(workflow, "client-1")

        self.assertEqual(workflow, original, "submit() must treat the workflow as opaque and never edit it")

    @patch("urllib.request.urlopen")
    def test_submit_raises_when_workflow_rejected(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(
            400, {"error": {"message": "invalid prompt"}, "node_errors": {"4": {}}}
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

    @patch("urllib.request.urlopen")
    def test_submit_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

    @patch("urllib.request.urlopen")
    def test_submit_raises_on_invalid_json_response(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"not json")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

    @patch("urllib.request.urlopen")
    def test_submit_http_error_message_includes_http_code_and_prompt_error_detail(self, mock_urlopen):
        # Mission 151: the real POST /prompt validation-failure body,
        # confirmed against comfyanonymous/ComfyUI's own source
        # (execution.py's validate_prompt() / server.py's route) —
        # {"error": {"message": ...}, "node_errors": {...}}. The
        # extracted detail must appear; node_errors/extra_info/details
        # must never leak into the message.
        mock_urlopen.side_effect = _http_error(
            400,
            {
                "error": {
                    "type": "prompt_outputs_failed_validation",
                    "message": "Prompt outputs failed validation",
                    "details": "UNIQUE_DETAILS_MARKER_SHOULD_NOT_LEAK",
                    "extra_info": {"marker": "UNIQUE_EXTRA_INFO_MARKER_SHOULD_NOT_LEAK"},
                },
                "node_errors": {"4": {"errors": ["UNIQUE_NODE_ERRORS_MARKER_SHOULD_NOT_LEAK"]}},
            },
        )

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        message = str(ctx.exception)
        self.assertIn("400", message)
        self.assertIn("Prompt outputs failed validation", message)
        self.assertNotIn("node_errors", message)
        self.assertNotIn("extra_info", message)
        self.assertNotIn("UNIQUE_DETAILS_MARKER_SHOULD_NOT_LEAK", message)
        self.assertNotIn("UNIQUE_EXTRA_INFO_MARKER_SHOULD_NOT_LEAK", message)
        self.assertNotIn("UNIQUE_NODE_ERRORS_MARKER_SHOULD_NOT_LEAK", message)

    @patch("urllib.request.urlopen")
    def test_submit_http_error_falls_back_to_top_level_message_field(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(503, {"message": "service temporarily overloaded"})

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        message = str(ctx.exception)
        self.assertIn("503", message)
        self.assertIn("service temporarily overloaded", message)

    @patch("urllib.request.urlopen")
    def test_submit_http_error_falls_back_to_code_and_reason_when_no_known_message_field(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(
            500, {"type": "internal_error", "details": "UNIQUE_UNUSED_DETAIL_MARKER"}
        )

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        message = str(ctx.exception)
        self.assertIn("500", message)
        self.assertNotIn("UNIQUE_UNUSED_DETAIL_MARKER", message)
        self.assertNotIn("internal_error", message)

    @patch("urllib.request.urlopen")
    def test_submit_http_error_with_invalid_json_body_still_raises_with_http_code(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://127.0.0.1:8188/prompt",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=io.BytesIO(b"<html>not json</html>"),
        )

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        message = str(ctx.exception)
        self.assertIn("500", message)
        # Mission 151: a non-JSON HTTPError body must never be reported
        # through the 2xx-only "invalid response" wording, which would
        # conflate a real HTTP failure with a malformed successful
        # response.
        self.assertNotIn("invalid response", message)

    @patch("urllib.request.urlopen")
    def test_submit_http_error_with_empty_body_still_raises_with_http_code(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://127.0.0.1:8188/prompt",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=io.BytesIO(b""),
        )

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        message = str(ctx.exception)
        self.assertIn("400", message)
        self.assertNotIn("invalid response", message)

    @patch("urllib.request.urlopen")
    def test_submit_http_error_message_includes_reason_when_exploitable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://127.0.0.1:8188/prompt",
            code=500,
            msg="Internal Server Error",
            hdrs=None,
            fp=io.BytesIO(b""),
        )

        with self.assertRaises(ComfyUIEngineError) as ctx:
            self.engine.submit({"1": {"class_type": "Foo", "inputs": {}}}, "client-1")

        self.assertIn("Internal Server Error", str(ctx.exception))


class ComfyUIEngineWaitForResultTest(unittest.TestCase):

    def setUp(self):
        self.engine = ComfyUIEngine(timeout=5.0)

    @patch("urllib.request.urlopen")
    def test_wait_for_result_returns_outputs_when_already_ready(self, mock_urlopen):
        history = {
            "abc-123": {
                "outputs": {
                    "9": {"images": [{"filename": "img.png", "subfolder": "", "type": "output"}]}
                }
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        outputs = self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertEqual(outputs["9"]["images"][0]["filename"], "img.png")

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_polls_until_ready(self, mock_urlopen, mock_sleep):
        not_ready = _FakeResponse(json.dumps({}).encode("utf-8"))
        ready = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "img.png"}]}}}}
            ).encode("utf-8")
        )
        mock_urlopen.side_effect = [not_ready, ready]

        outputs = self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertEqual(outputs["9"]["images"][0]["filename"], "img.png")
        self.assertEqual(mock_urlopen.call_count, 2)
        mock_sleep.assert_called_once_with(0.01)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_times_out_without_result(self, mock_urlopen, mock_sleep):
        mock_urlopen.return_value = _FakeResponse(json.dumps({}).encode("utf-8"))
        engine = ComfyUIEngine(timeout=0.0)

        with self.assertRaises(ComfyUIEngineError):
            engine.wait_for_result("abc-123", poll_interval=0.01)

    @patch("urllib.request.urlopen")
    def test_wait_for_result_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_does_not_stop_on_outputs_without_images_key(self, mock_urlopen, mock_sleep):
        # A node ran and produced *some* output, but none of it is an
        # image (e.g. a non-image node, or the image step hasn't
        # landed in this history snapshot) — must not be treated as
        # a finished, exploitable result.
        not_yet_exploitable = _FakeResponse(
            json.dumps({"abc-123": {"outputs": {"3": {"latents": ["something"]}}}}).encode("utf-8")
        )
        ready = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "img.png"}]}}}}
            ).encode("utf-8")
        )
        mock_urlopen.side_effect = [not_yet_exploitable, ready]

        outputs = self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertEqual(outputs["9"]["images"][0]["filename"], "img.png")
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_does_not_stop_on_empty_images_list(self, mock_urlopen, mock_sleep):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"abc-123": {"outputs": {"9": {"images": []}}}}).encode("utf-8")
        )
        engine = ComfyUIEngine(timeout=0.0)

        with self.assertRaises(ComfyUIEngineError):
            engine.wait_for_result("abc-123", poll_interval=0.01)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_does_not_stop_on_image_reference_missing_filename(self, mock_urlopen, mock_sleep):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"subfolder": "", "type": "output"}]}}}}
            ).encode("utf-8")
        )
        engine = ComfyUIEngine(timeout=0.0)

        with self.assertRaises(ComfyUIEngineError):
            engine.wait_for_result("abc-123", poll_interval=0.01)

    # Mission 150: terminal-error detection (status.status_str == "error"),
    # checked before the image-based success check above.

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_fails_fast_on_execution_error_with_detail(self, mock_urlopen, mock_sleep):
        # Also covers "informations sensibles/volumineuses de debug" (§12.G
        # of MISSION_150.md): traceback/current_inputs/current_outputs are
        # present in the simulated ComfyUI response but must never leak
        # into the raised message.
        history = {
            "abc-123": {
                "outputs": {},
                "status": {
                    "status_str": "error",
                    "completed": False,
                    "messages": [
                        ["execution_start", {"prompt_id": "abc-123"}],
                        [
                            "execution_error",
                            {
                                "prompt_id": "abc-123",
                                "node_id": "7",
                                "node_type": "KSampler",
                                "exception_type": "RuntimeError",
                                "exception_message": "CUDA out of memory",
                                "traceback": ["some huge traceback line"],
                                "current_inputs": {"huge": "debug blob"},
                                "current_outputs": {"huge": "debug blob"},
                            },
                        ],
                    ],
                },
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        message = str(context.exception)
        self.assertIn("KSampler", message)
        self.assertIn("CUDA out of memory", message)
        self.assertNotIn("traceback", message)
        self.assertNotIn("huge traceback", message)
        self.assertNotIn("debug blob", message)

        # Fail-fast, demonstrated by call count rather than timing: a
        # single history response already carrying a terminal error must
        # raise immediately — no second poll, no sleep, no timeout wait.
        self.assertEqual(mock_urlopen.call_count, 1)
        mock_sleep.assert_not_called()

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_fails_fast_on_execution_interrupted(self, mock_urlopen, mock_sleep):
        history = {
            "abc-123": {
                "outputs": {},
                "status": {
                    "status_str": "error",
                    "completed": False,
                    "messages": [
                        [
                            "execution_interrupted",
                            {
                                "prompt_id": "abc-123",
                                "node_id": "7",
                                "node_type": "KSampler",
                                "executed": ["3", "5"],
                            },
                        ],
                    ],
                },
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        message = str(context.exception)
        self.assertIn("interrupted", message)
        self.assertIn("KSampler", message)
        # An interruption is never worded as a node crash caused by
        # Toolkit itself — it may come from anything calling ComfyUI's
        # own /interrupt outside this Toolkit's request.
        self.assertNotIn("failed", message)
        self.assertEqual(mock_urlopen.call_count, 1)
        mock_sleep.assert_not_called()

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_fails_fast_with_generic_fallback_when_no_usable_message(
        self, mock_urlopen, mock_sleep
    ):
        history = {
            "abc-123": {
                "outputs": {},
                "status": {"status_str": "error", "completed": False, "messages": []},
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertIn("abc-123", str(context.exception))
        self.assertEqual(mock_urlopen.call_count, 1)
        mock_sleep.assert_not_called()

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_prioritizes_terminal_error_over_exploitable_image(self, mock_urlopen, mock_sleep):
        # An upstream node's output can be cached even though a later
        # node in the same graph crashes — the terminal error must still
        # win, and the partial image must never be returned as if it
        # were the intended result.
        history = {
            "abc-123": {
                "outputs": {"9": {"images": [{"filename": "partial.png"}]}},
                "status": {
                    "status_str": "error",
                    "completed": False,
                    "messages": [
                        ["execution_error", {"node_type": "Upscale", "exception_message": "boom"}],
                    ],
                },
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertIn("Upscale", str(context.exception))

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_ignores_unrecognized_status_str_and_keeps_image_based_success(
        self, mock_urlopen, mock_sleep
    ):
        not_ready = _FakeResponse(
            json.dumps({"abc-123": {"outputs": {}, "status": {"status_str": "running"}}}).encode("utf-8")
        )
        ready = _FakeResponse(
            json.dumps(
                {
                    "abc-123": {
                        "outputs": {"9": {"images": [{"filename": "img.png"}]}},
                        "status": {"status_str": "success", "completed": True},
                    }
                }
            ).encode("utf-8")
        )
        mock_urlopen.side_effect = [not_ready, ready]

        outputs = self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertEqual(outputs["9"]["images"][0]["filename"], "img.png")
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_treats_non_dict_status_as_unknown_state(self, mock_urlopen, mock_sleep):
        # A bare "status": "error" string is not structured proof of a
        # terminal error — must never be treated as one.
        not_ready = _FakeResponse(json.dumps({"abc-123": {"outputs": {}, "status": "error"}}).encode("utf-8"))
        ready = _FakeResponse(
            json.dumps({"abc-123": {"outputs": {"9": {"images": [{"filename": "img.png"}]}}}}).encode("utf-8")
        )
        mock_urlopen.side_effect = [not_ready, ready]

        outputs = self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertEqual(outputs["9"]["images"][0]["filename"], "img.png")

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_skips_malformed_message_entries_without_crashing(self, mock_urlopen, mock_sleep):
        history = {
            "abc-123": {
                "outputs": {},
                "status": {
                    "status_str": "error",
                    "messages": [
                        "not-a-pair",
                        ["execution_error"],
                        ["execution_error", "not-a-dict"],
                        ["execution_error", {"node_type": "KSampler", "exception_message": "boom"}],
                    ],
                },
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        message = str(context.exception)
        self.assertIn("KSampler", message)
        self.assertIn("boom", message)

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_fails_fast_with_non_list_messages_without_crashing(self, mock_urlopen, mock_sleep):
        history = {
            "abc-123": {
                "outputs": {},
                "status": {"status_str": "error", "messages": "not-a-list"},
            }
        }
        mock_urlopen.return_value = _FakeResponse(json.dumps(history).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        self.assertIn("abc-123", str(context.exception))

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_wait_for_result_fails_fast_on_http_error_during_polling(self, mock_urlopen, mock_sleep):
        # Mission 151: an HTTPError encountered while polling /history
        # must never be silently absorbed as "not ready yet" — it must
        # raise on the very first history response, never reach the
        # generic timeout, and never poll again.
        mock_urlopen.side_effect = _http_error(500, {"error": {"message": "database connection lost"}})

        with self.assertRaises(ComfyUIEngineError) as context:
            self.engine.wait_for_result("abc-123", poll_interval=0.01)

        message = str(context.exception)
        self.assertIn("500", message)
        self.assertIn("database connection lost", message)
        self.assertNotIn("Timed out", message)
        mock_urlopen.assert_called_once()
        mock_sleep.assert_not_called()


class ComfyUIEngineDownloadOutputTest(unittest.TestCase):

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    @patch("urllib.request.urlopen")
    def test_download_output_writes_file_and_returns_path(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"fake-image-bytes")

        path = self.engine.download_output("img.png", "", "output", self.tmp_dir)

        self.assertEqual(Path(path).parent, Path(self.tmp_dir))
        self.assertRegex(Path(path).name, _LOCAL_PNG_NAME)
        self.assertEqual(Path(path).read_bytes(), b"fake-image-bytes")

        sent_request = mock_urlopen.call_args[0][0]
        self.assertIn("filename=img.png", sent_request.full_url)
        self.assertIn("type=output", sent_request.full_url)

    @patch("urllib.request.urlopen")
    def test_download_output_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.download_output("img.png", "", "output", self.tmp_dir)

    @patch("urllib.request.urlopen")
    def test_download_output_raises_on_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(404, {"error": "not found"})

        with self.assertRaises(ComfyUIEngineError):
            self.engine.download_output("missing.png", "", "output", self.tmp_dir)

    @patch("urllib.request.urlopen")
    def test_download_output_url_encodes_special_characters(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"bytes")

        path = self.engine.download_output(
            "my image (1).png", "café / sub", "output", self.tmp_dir
        )

        # The request sent to ComfyUI must carry percent-encoded query
        # values — a raw space or "/" in a query parameter would be
        # ambiguous/invalid.
        sent_request = mock_urlopen.call_args[0][0]
        self.assertIn("filename=my+image+%281%29.png", sent_request.full_url)
        self.assertIn("subfolder=caf%C3%A9+%2F+sub", sent_request.full_url)

        # The local file, however, is written under a name of its own:
        # neither the original filename nor any percent-encoding of it
        # leaks into the filesystem path.
        self.assertEqual(Path(path).parent, Path(self.tmp_dir))
        self.assertRegex(Path(path).name, _LOCAL_PNG_NAME)
        self.assertEqual(Path(path).read_bytes(), b"bytes")

    @patch("urllib.request.urlopen")
    def test_download_output_writes_bytes_without_any_transformation(self, mock_urlopen):
        # Arbitrary, non-image-like bytes: download_output must not
        # attempt to decode, validate, or reinterpret the payload in
        # any way — it is agnostic to the image format/origin.
        raw_bytes = bytes(range(256))
        mock_urlopen.return_value = _FakeResponse(raw_bytes)

        path = self.engine.download_output("raw.bin", "", "output", self.tmp_dir)

        self.assertEqual(Path(path).read_bytes(), raw_bytes)


class ComfyUIEngineUploadImageTest(unittest.TestCase):
    """
    Mission 021: upload_image() is a pure transport primitive — these
    tests deliberately never attach any semantic role (identity,
    clothing, environment, pose...) to an uploaded image; that concept
    does not exist yet anywhere in the codebase. The independence test
    at the end exists specifically to demonstrate the property a future
    1..N-image orchestration will rely on: no state survives between
    calls.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.image_path = str(Path(self.tmp_dir) / "portrait.png")
        Path(self.image_path).write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")

    @staticmethod
    def _success_response(name="portrait.png", subfolder="", type_="input"):
        return _FakeResponse(
            json.dumps({"name": name, "subfolder": subfolder, "type": type_}).encode("utf-8")
        )

    @patch("urllib.request.urlopen")
    def test_upload_image_returns_structured_response_on_success(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response(
            name="portrait.png", subfolder="characters", type_="input"
        )

        result = self.engine.upload_image(self.image_path, subfolder="characters")

        self.assertEqual(
            result, {"name": "portrait.png", "subfolder": "characters", "type": "input"}
        )

    @patch("urllib.request.urlopen")
    def test_upload_image_posts_multipart_to_upload_endpoint(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response()

        self.engine.upload_image(self.image_path)

        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/upload/image"))
        content_type_header = sent_request.get_header("Content-type")
        self.assertTrue(content_type_header.startswith("multipart/form-data; boundary="))

    @patch("urllib.request.urlopen")
    def test_upload_image_carries_exact_filename_and_bytes(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response()
        raw_bytes = Path(self.image_path).read_bytes()

        self.engine.upload_image(self.image_path)

        body = mock_urlopen.call_args[0][0].data
        self.assertIn(b'filename="portrait.png"', body)
        self.assertIn(raw_bytes, body)

    @patch("urllib.request.urlopen")
    def test_upload_image_sends_type_input(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response()

        self.engine.upload_image(self.image_path)

        body = mock_urlopen.call_args[0][0].data
        self.assertIn(b'name="type"', body)
        self.assertIn(b"\r\n\r\ninput\r\n", body)

    @patch("urllib.request.urlopen")
    def test_upload_image_forwards_subfolder_in_request_and_return_value(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response(subfolder="characters/alice")

        result = self.engine.upload_image(self.image_path, subfolder="characters/alice")

        body = mock_urlopen.call_args[0][0].data
        self.assertIn(b'name="subfolder"', body)
        self.assertIn(b"characters/alice", body)
        self.assertEqual(result["subfolder"], "characters/alice")

    @patch("urllib.request.urlopen")
    def test_upload_image_overwrite_true_sends_overwrite_field(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response()

        self.engine.upload_image(self.image_path, overwrite=True)

        body = mock_urlopen.call_args[0][0].data
        self.assertIn(b'name="overwrite"', body)
        self.assertIn(b"\r\n\r\ntrue\r\n", body)

    @patch("urllib.request.urlopen")
    def test_upload_image_overwrite_false_omits_overwrite_field(self, mock_urlopen):
        mock_urlopen.return_value = self._success_response()

        self.engine.upload_image(self.image_path, overwrite=False)

        body = mock_urlopen.call_args[0][0].data
        self.assertNotIn(b'name="overwrite"', body)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_name_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"subfolder": "", "type": "input"}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_name_is_empty_string(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"name": "", "subfolder": "", "type": "input"}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_subfolder_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"name": "portrait.png", "type": "input"}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_subfolder_is_not_a_string(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"name": "portrait.png", "subfolder": 123, "type": "input"}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_type_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"name": "portrait.png", "subfolder": ""}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_type_is_empty_string(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"name": "portrait.png", "subfolder": "", "type": ""}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_on_invalid_json_response(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"not json")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_on_http_error_with_empty_body(self, mock_urlopen):
        # The real ComfyUI /upload/image endpoint returns a bare 400
        # with no JSON body for a missing file field or a path
        # traversal attempt — verified against server.py's
        # image_upload().
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="http://127.0.0.1:8188/upload/image",
            code=400,
            msg="error",
            hdrs=None,
            fp=io.BytesIO(b""),
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.upload_image(self.image_path)

    def test_upload_image_raises_file_not_found_error_uncaught_for_missing_local_file(self):
        # Local filesystem precondition, not a ComfyUI protocol error —
        # same convention already used by download_output() for a
        # missing/unwritable output_directory. Must never be wrapped
        # into ComfyUIEngineError.
        missing_path = str(Path(self.tmp_dir) / "does_not_exist.png")

        with self.assertRaises(FileNotFoundError):
            self.engine.upload_image(missing_path)

    @patch("urllib.request.urlopen")
    def test_upload_image_two_independent_calls_produce_two_independent_results(self, mock_urlopen):
        # Demonstrates the property a future 1..N-image orchestration
        # will rely on: ComfyUIEngine keeps no upload-related state on
        # self, so two calls for two different local images (no role
        # concept involved) never interfere with each other.
        second_image_path = str(Path(self.tmp_dir) / "outfit.png")
        Path(second_image_path).write_bytes(b"different-bytes-for-second-image")

        mock_urlopen.side_effect = [
            self._success_response(name="portrait.png", subfolder="", type_="input"),
            self._success_response(name="outfit.png", subfolder="clothing", type_="input"),
        ]

        first_result = self.engine.upload_image(self.image_path)
        second_result = self.engine.upload_image(second_image_path, subfolder="clothing")

        self.assertEqual(
            first_result, {"name": "portrait.png", "subfolder": "", "type": "input"}
        )
        self.assertEqual(
            second_result, {"name": "outfit.png", "subfolder": "clothing", "type": "input"}
        )

        first_body = mock_urlopen.call_args_list[0][0][0].data
        second_body = mock_urlopen.call_args_list[1][0][0].data
        self.assertIn(b'filename="portrait.png"', first_body)
        self.assertIn(b'filename="outfit.png"', second_body)
        self.assertNotEqual(first_body, second_body)


class ComfyUIEngineListCheckpointsTest(unittest.TestCase):
    """
    Mission 025: list_checkpoints() asks the running ComfyUI server
    which checkpoints it actually exposes (GET /object_info/
    CheckpointLoaderSimple) instead of scanning any local filesystem —
    chosen specifically because ComfyUI Desktop resolves checkpoints
    through its own extra_model_paths/shared_models.yaml mechanism,
    which this method never has to know about (see MISSION_025.md).
    """

    def setUp(self):
        self.engine = ComfyUIEngine()

    @staticmethod
    def _object_info_response(checkpoint_names):
        return _FakeResponse(
            json.dumps(
                {
                    "CheckpointLoaderSimple": {
                        "input": {"required": {"ckpt_name": [checkpoint_names, {}]}},
                        "output": ["MODEL", "CLIP", "VAE"],
                    }
                }
            ).encode("utf-8")
        )

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_returns_multiple_checkpoint_names(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(
            ["Juggernaut-XL_v9.safetensors", "v1-5-pruned-emaonly-fp16.safetensors"]
        )

        checkpoints = self.engine.list_checkpoints()

        self.assertEqual(
            checkpoints, ["Juggernaut-XL_v9.safetensors", "v1-5-pruned-emaonly-fp16.safetensors"]
        )

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_returns_single_checkpoint_name(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["only.safetensors"])

        checkpoints = self.engine.list_checkpoints()

        self.assertEqual(checkpoints, ["only.safetensors"])

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_returns_empty_list_when_server_exposes_none(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response([])

        checkpoints = self.engine.list_checkpoints()

        self.assertEqual(checkpoints, [])

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_sends_get_request_to_object_info_endpoint(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])

        self.engine.list_checkpoints()

        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/object_info/CheckpointLoaderSimple"))
        self.assertEqual(sent_request.get_method(), "GET")

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_return_value_is_a_flat_list_of_strings_only(self, mock_urlopen):
        # Never leak ComfyUI's raw object_info structure (input/output
        # node metadata, etc.) to callers — only plain checkpoint names.
        mock_urlopen.return_value = self._object_info_response(["a.safetensors", "b.safetensors"])

        checkpoints = self.engine.list_checkpoints()

        self.assertIsInstance(checkpoints, list)
        for name in checkpoints:
            self.assertIsInstance(name, str)

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_ignores_non_string_entries_defensively(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["good.safetensors", 42, None])

        checkpoints = self.engine.list_checkpoints()

        self.assertEqual(checkpoints, ["good.safetensors"])

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_when_checkpoint_loader_simple_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(json.dumps({}).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_on_unexpected_shape(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"CheckpointLoaderSimple": {"input": {"required": {}}}}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_when_ckpt_name_is_not_a_list(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps(
                {
                    "CheckpointLoaderSimple": {
                        "input": {"required": {"ckpt_name": "not-a-list"}}
                    }
                }
            ).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_on_invalid_json_response(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"not json")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_on_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(404, {"error": "not found"})

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_raises_on_socket_timeout(self, mock_urlopen):
        mock_urlopen.side_effect = socket.timeout("timed out")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_checkpoints()

    def test_list_checkpoints_raises_on_structurally_invalid_base_url(self):
        # urlopen() raises a bare ValueError (not URLError/OSError) for
        # a URL with no scheme — e.g. an empty comfyui_url — must still
        # surface as ComfyUIEngineError, never as a raw ValueError.
        engine = ComfyUIEngine(base_url="")

        with self.assertRaises(ComfyUIEngineError):
            engine.list_checkpoints()

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_uses_the_engine_instance_timeout(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])
        engine = ComfyUIEngine(timeout=5.0)

        engine.list_checkpoints()

        self.assertEqual(mock_urlopen.call_args.kwargs.get("timeout"), 5.0)

    @patch("urllib.request.urlopen")
    def test_list_checkpoints_forwards_a_custom_timeout_to_urlopen(self, mock_urlopen):
        # Mission 108: same per-call override rationale as
        # list_samplers()/list_schedulers() (Mission 096) — an
        # interactive "refresh checkpoints" caller (InferencePage) must
        # be able to use a short discovery-specific timeout instead of
        # this instance's own long, generation-appropriate default.
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])
        engine = ComfyUIEngine(timeout=120.0)

        engine.list_checkpoints(timeout=5.0)

        self.assertEqual(mock_urlopen.call_args.kwargs.get("timeout"), 5.0)


class ComfyUIEngineCheckConnectionTest(unittest.TestCase):
    """
    Mission 112: check_connection() is a thin wrapper around
    list_checkpoints() — same GET /object_info/CheckpointLoaderSimple
    call, same structural validation, no new HTTP path. A structurally
    valid response (empty checkpoint list included) is True; any
    failure already raised by list_checkpoints() propagates unchanged,
    never swallowed into a bare False.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()

    @staticmethod
    def _object_info_response(checkpoint_names):
        return _FakeResponse(
            json.dumps(
                {
                    "CheckpointLoaderSimple": {
                        "input": {"required": {"ckpt_name": [checkpoint_names, {}]}},
                        "output": ["MODEL", "CLIP", "VAE"],
                    }
                }
            ).encode("utf-8")
        )

    @patch("urllib.request.urlopen")
    def test_returns_true_on_a_structurally_valid_response_with_checkpoints(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])

        self.assertTrue(self.engine.check_connection())

    @patch("urllib.request.urlopen")
    def test_returns_true_on_a_structurally_valid_response_with_zero_checkpoints(
        self, mock_urlopen
    ):
        # A reachable, correctly configured server exposing no
        # checkpoint yet must never be reported as unreachable.
        mock_urlopen.return_value = self._object_info_response([])

        self.assertTrue(self.engine.check_connection())

    @patch("urllib.request.urlopen")
    def test_propagates_comfyui_engine_error_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.check_connection()

    @patch("urllib.request.urlopen")
    def test_propagates_comfyui_engine_error_on_structurally_invalid_response(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(json.dumps({}).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError):
            self.engine.check_connection()

    @patch("urllib.request.urlopen")
    def test_forwards_a_custom_timeout_to_urlopen(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])

        self.engine.check_connection(timeout=5.0)

        self.assertEqual(mock_urlopen.call_args.kwargs.get("timeout"), 5.0)


class ComfyUIEngineListLorasTest(unittest.TestCase):
    """
    Mission 059: list_loras() asks the running ComfyUI server which
    LoRA it actually exposes (GET /object_info/LoraLoader) — the exact
    same mechanism as list_checkpoints() (Mission 025), one node class
    earlier. Never scans a local filesystem, never reads
    LoRA.files/LoRAManager — that mapping does not exist (see
    ApplicationSettings.comfyui_lora_name's own docstring).
    """

    def setUp(self):
        self.engine = ComfyUIEngine()

    @staticmethod
    def _object_info_response(lora_names):
        return _FakeResponse(
            json.dumps(
                {
                    "LoraLoader": {
                        "input": {
                            "required": {
                                "lora_name": [lora_names, {}],
                                "strength_model": ["FLOAT", {"default": 1.0}],
                                "strength_clip": ["FLOAT", {"default": 1.0}],
                            }
                        },
                        "output": ["MODEL", "CLIP"],
                    }
                }
            ).encode("utf-8")
        )

    @patch("urllib.request.urlopen")
    def test_list_loras_returns_multiple_lora_names(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(
            ["style_a.safetensors", "style_b.safetensors"]
        )

        loras = self.engine.list_loras()

        self.assertEqual(loras, ["style_a.safetensors", "style_b.safetensors"])

    @patch("urllib.request.urlopen")
    def test_list_loras_returns_empty_list_when_server_exposes_none(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response([])

        loras = self.engine.list_loras()

        self.assertEqual(loras, [])

    @patch("urllib.request.urlopen")
    def test_list_loras_sends_get_request_to_object_info_endpoint(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["a.safetensors"])

        self.engine.list_loras()

        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/object_info/LoraLoader"))
        self.assertEqual(sent_request.get_method(), "GET")

    @patch("urllib.request.urlopen")
    def test_list_loras_ignores_non_string_entries_defensively(self, mock_urlopen):
        mock_urlopen.return_value = self._object_info_response(["good.safetensors", 42, None])

        loras = self.engine.list_loras()

        self.assertEqual(loras, ["good.safetensors"])

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_when_lora_loader_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(json.dumps({}).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_on_unexpected_shape(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"LoraLoader": {"input": {"required": {}}}}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_when_lora_name_is_not_a_list(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps(
                {"LoraLoader": {"input": {"required": {"lora_name": "not-a-list"}}}}
            ).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_on_invalid_json_response(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(b"not json")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_on_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(404, {"error": "not found"})

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    @patch("urllib.request.urlopen")
    def test_list_loras_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_loras()

    def test_list_loras_raises_on_structurally_invalid_base_url(self):
        engine = ComfyUIEngine(base_url="")

        with self.assertRaises(ComfyUIEngineError):
            engine.list_loras()


class ComfyUIEngineGenerateImageTest(unittest.TestCase):

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    @patch("urllib.request.urlopen")
    def test_generate_image_full_flow_returns_downloaded_path(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {
                    "abc-123": {
                        "outputs": {
                            "9": {
                                "images": [
                                    {"filename": "result.png", "subfolder": "", "type": "output"}
                                ]
                            }
                        }
                    }
                }
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"generated-image-bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        path = self.engine.generate_image("a red fox in a forest", self.tmp_dir)

        self.assertEqual(Path(path).parent, Path(self.tmp_dir))
        self.assertRegex(Path(path).name, _LOCAL_PNG_NAME)
        self.assertEqual(Path(path).read_bytes(), b"generated-image-bytes")

        # The prompt text actually reaches the submitted workflow.
        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertEqual(submitted_body["prompt"]["6"]["inputs"]["text"], "a red fox in a forest")

    @patch("urllib.request.urlopen")
    def test_generate_image_forwards_checkpoint_name_override(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        self.engine.generate_image(
            "a fox", self.tmp_dir, checkpoint_name="v1-5-pruned-emaonly-fp16.safetensors"
        )

        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertEqual(
            submitted_body["prompt"]["4"]["inputs"]["ckpt_name"],
            "v1-5-pruned-emaonly-fp16.safetensors",
        )

    @patch("time.sleep")
    @patch("urllib.request.urlopen")
    def test_generate_image_raises_when_no_image_ever_appears(self, mock_urlopen, mock_sleep):
        # wait_for_result() must never treat "outputs" without an
        # exploitable image as a finished result (see
        # ComfyUIEngineWaitForResultTest) — so with a history that
        # never carries an image, generate_image() ultimately fails
        # via wait_for_result()'s timeout, not via an early "no image"
        # short-circuit after a single poll.
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        no_image_response = _FakeResponse(json.dumps({"abc-123": {"outputs": {"9": {}}}}).encode("utf-8"))
        mock_urlopen.side_effect = [submit_response] + [no_image_response] * 5

        engine = ComfyUIEngine(timeout=0.0)

        with self.assertRaises(ComfyUIEngineError):
            engine.generate_image("a red fox in a forest", self.tmp_dir)

    @patch("urllib.request.urlopen")
    def test_generate_image_without_reference_submits_txt2img_workflow(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        self.engine.generate_image("a red fox", self.tmp_dir)

        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertNotIn("10", submitted_body["prompt"])
        self.assertEqual(submitted_body["prompt"]["5"]["class_type"], "EmptyLatentImage")

    @patch("urllib.request.urlopen")
    def test_generate_image_with_reference_submits_img2img_workflow(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}
        self.engine.generate_image("a red fox", self.tmp_dir, reference_image=reference_image)

        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertEqual(submitted_body["prompt"]["10"]["class_type"], "LoadImage")
        self.assertEqual(submitted_body["prompt"]["10"]["inputs"]["image"], "portrait.png")
        self.assertEqual(submitted_body["prompt"]["5"]["class_type"], "VAEEncode")

    @patch("urllib.request.urlopen")
    def test_generate_image_forwards_custom_denoise_to_the_img2img_workflow(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}
        self.engine.generate_image(
            "a red fox", self.tmp_dir, reference_image=reference_image, denoise=0.3
        )

        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertEqual(submitted_body["prompt"]["3"]["inputs"]["denoise"], 0.3)

    @patch("urllib.request.urlopen")
    def test_generate_image_omitted_denoise_preserves_the_historical_default(self, mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}
        self.engine.generate_image("a red fox", self.tmp_dir, reference_image=reference_image)

        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        submitted_body = json.loads(submit_call_request.data.decode("utf-8"))
        self.assertEqual(
            submitted_body["prompt"]["3"]["inputs"]["denoise"], comfyui_engine.DEFAULT_IMG2IMG_DENOISE
        )


class ComfyUIEngineGenerateImageLoraTest(unittest.TestCase):
    """
    Mission 059: generate_image()'s lora_name/lora_strength forward
    unexamined to whichever builder runs (txt2img by default, img2img
    when a reference is given) — entirely independent of
    reference_image/denoise. lora_name="" (the default, unchanged from
    before this mission) must reproduce the exact submitted workflow
    every pre-Mission-059 test above already asserts.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _mock_success_sequence(mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

    @patch("urllib.request.urlopen")
    def test_generate_image_without_lora_never_adds_a_lora_loader_node_txt2img(self, mock_urlopen):
        self._mock_success_sequence(mock_urlopen)

        self.engine.generate_image("a red fox", self.tmp_dir)

        submitted = json.loads(mock_urlopen.call_args_list[0][0][0].data.decode("utf-8"))["prompt"]
        self.assertNotIn("11", submitted)
        self.assertEqual(submitted["3"]["inputs"]["model"], ["4", 0])
        self.assertEqual(submitted["6"]["inputs"]["clip"], ["4", 1])
        self.assertEqual(submitted["7"]["inputs"]["clip"], ["4", 1])

    @patch("urllib.request.urlopen")
    def test_generate_image_without_lora_never_adds_a_lora_loader_node_img2img(self, mock_urlopen):
        self._mock_success_sequence(mock_urlopen)
        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}

        self.engine.generate_image("a red fox", self.tmp_dir, reference_image=reference_image)

        submitted = json.loads(mock_urlopen.call_args_list[0][0][0].data.decode("utf-8"))["prompt"]
        self.assertNotIn("11", submitted)
        self.assertEqual(submitted["3"]["inputs"]["model"], ["4", 0])
        self.assertEqual(submitted["6"]["inputs"]["clip"], ["4", 1])
        self.assertEqual(submitted["7"]["inputs"]["clip"], ["4", 1])

    @patch("urllib.request.urlopen")
    def test_generate_image_forwards_lora_name_and_strength_to_txt2img_workflow(self, mock_urlopen):
        self._mock_success_sequence(mock_urlopen)

        self.engine.generate_image(
            "a red fox", self.tmp_dir, lora_name="style.safetensors", lora_strength=0.6
        )

        submitted = json.loads(mock_urlopen.call_args_list[0][0][0].data.decode("utf-8"))["prompt"]
        self.assertEqual(submitted["11"]["class_type"], "LoraLoader")
        self.assertEqual(submitted["11"]["inputs"]["lora_name"], "style.safetensors")
        self.assertEqual(submitted["11"]["inputs"]["strength_model"], 0.6)
        self.assertEqual(submitted["11"]["inputs"]["strength_clip"], 0.6)
        self.assertEqual(submitted["3"]["inputs"]["model"], ["11", 0])
        self.assertEqual(submitted["6"]["inputs"]["clip"], ["11", 1])
        self.assertEqual(submitted["7"]["inputs"]["clip"], ["11", 1])
        # vae must stay wired to the checkpoint — LoraLoader never
        # outputs one.
        self.assertEqual(submitted["8"]["inputs"]["vae"], ["4", 2])

    @patch("urllib.request.urlopen")
    def test_generate_image_forwards_lora_name_and_strength_to_img2img_workflow(self, mock_urlopen):
        self._mock_success_sequence(mock_urlopen)
        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}

        self.engine.generate_image(
            "a red fox",
            self.tmp_dir,
            reference_image=reference_image,
            lora_name="style.safetensors",
            lora_strength=0.6,
        )

        submitted = json.loads(mock_urlopen.call_args_list[0][0][0].data.decode("utf-8"))["prompt"]
        self.assertEqual(submitted["11"]["class_type"], "LoraLoader")
        self.assertEqual(submitted["11"]["inputs"]["lora_name"], "style.safetensors")
        self.assertEqual(submitted["11"]["inputs"]["strength_model"], 0.6)
        self.assertEqual(submitted["11"]["inputs"]["strength_clip"], 0.6)
        self.assertEqual(submitted["3"]["inputs"]["model"], ["11", 0])
        self.assertEqual(submitted["6"]["inputs"]["clip"], ["11", 1])
        self.assertEqual(submitted["7"]["inputs"]["clip"], ["11", 1])
        # The reference/pose_composition mechanism (Mission 023/056) is
        # entirely untouched by LoRA: still wired to node "5"/"10", vae
        # still directly from the checkpoint.
        self.assertEqual(submitted["5"]["inputs"]["pixels"], ["10", 0])
        self.assertEqual(submitted["8"]["inputs"]["vae"], ["4", 2])
        self.assertEqual(submitted["10"]["inputs"]["image"], "portrait.png")


class ComfyUIEngineArchitecturalConstraintsTest(unittest.TestCase):
    """
    Mission 012's explicit architectural requirements: ComfyUIEngine
    must import no src.domain object, and its generic contract
    (everything except the clearly-separated workflow builders, moved
    to src/engines/workflows/ in Mission 023) must carry no knowledge
    of any particular model or provider.
    """

    def test_module_does_not_import_domain(self):
        source = Path(comfyui_engine.__file__).read_text(encoding="utf-8")
        import_lines = [line.strip() for line in source.splitlines() if "domain" in line.lower()]
        offending = [
            line for line in import_lines if line.startswith("import ") or line.startswith("from ")
        ]
        self.assertEqual(offending, [])

    def test_generic_primitives_carry_no_provider_specific_parameters(self):
        # __init__/submit/wait_for_result/download_output are the true
        # generic contract (Mission 012). generate_image() is
        # deliberately excluded here: Mission 013 gave it an optional
        # checkpoint_name (see test_checkpoint_name_is_forwardable_to_
        # generate_image below) precisely because a real integration
        # demonstrated the need — it stays a convenience method, not
        # part of the generic contract these primitives define.
        forbidden_terms = ("checkpoint", "sdxl", "flux", "lora", "gemini", "gpt", "nano_banana")

        for method_name in ("__init__", "submit", "wait_for_result", "download_output"):
            signature = inspect.signature(getattr(ComfyUIEngine, method_name))
            parameter_names = " ".join(signature.parameters.keys()).lower()
            for term in forbidden_terms:
                self.assertNotIn(
                    term,
                    parameter_names,
                    f"{method_name}() must not reference '{term}' — that belongs to the workflow builders only",
                )

    def test_checkpoint_name_is_isolated_to_the_txt2img_workflow_builder(self):
        signature = inspect.signature(build_txt2img_workflow)
        self.assertIn("checkpoint_name", signature.parameters)

    def test_reference_image_is_isolated_to_the_img2img_workflow_builder(self):
        signature = inspect.signature(build_img2img_workflow)
        self.assertIn("reference_image", signature.parameters)
        signature = inspect.signature(build_txt2img_workflow)
        self.assertNotIn("reference_image", signature.parameters)

    def test_checkpoint_name_is_forwardable_to_generate_image(self):
        # Mission 013: a real ComfyUI installation does not necessarily
        # have a checkpoint under DEMO_CHECKPOINT_NAME's exact default
        # name (confirmed empirically, Mission 012's post-release smoke
        # test) — generate_image() must let a caller override it,
        # additively and backward-compatibly (a default is still
        # provided).
        signature = inspect.signature(ComfyUIEngine.generate_image)
        self.assertIn("checkpoint_name", signature.parameters)
        self.assertEqual(
            signature.parameters["checkpoint_name"].default,
            comfyui_engine.DEMO_CHECKPOINT_NAME,
        )

    def test_generic_primitives_never_reference_a_workflow_builder(self):
        forbidden_terms = (
            "build_demo_workflow",
            "build_txt2img_workflow",
            "build_img2img_workflow",
            "checkpoint",
            "demo_checkpoint_name",
            "reference_image",
        )

        # Mission 023: _submit_and_download() is the shared submit ->
        # wait -> download sequence generate_image() delegates to for
        # both graphs — it must stay just as workflow-agnostic as the
        # three primitives it is built from.
        for method_name in ("submit", "wait_for_result", "download_output", "_submit_and_download"):
            body = inspect.getsource(getattr(ComfyUIEngine, method_name)).lower()
            for term in forbidden_terms:
                self.assertNotIn(
                    term,
                    body,
                    f"{method_name}() must stay independent from any specific workflow builder",
                )

        # Only generate_image() — the convenience method — is allowed
        # to know about the workflow builders, and it must know about
        # both (txt2img by default, img2img when a reference is given).
        generate_image_body = inspect.getsource(ComfyUIEngine.generate_image).lower()
        self.assertIn("build_txt2img_workflow", generate_image_body)
        self.assertIn("build_img2img_workflow", generate_image_body)


class ComfyUIEngineListSamplersTest(unittest.TestCase):
    """
    Mission 096: list_samplers() asks the running ComfyUI server which
    sampler_name values its own KSampler node actually accepts (GET
    /object_info/KSampler) — same mechanism as list_checkpoints()/
    list_loras() above, one node class over. Never a list hardcoded in
    this codebase (see MISSION_096.md section 6).
    """

    def setUp(self):
        self.engine = ComfyUIEngine()

    @staticmethod
    def _ksampler_object_info_response(sampler_names, scheduler_names):
        return _FakeResponse(
            json.dumps(
                {
                    "KSampler": {
                        "input": {
                            "required": {
                                "sampler_name": [sampler_names, {}],
                                "scheduler": [scheduler_names, {}],
                                "seed": ["INT", {"default": 0}],
                                "steps": ["INT", {"default": 20}],
                                "cfg": ["FLOAT", {"default": 8.0}],
                            }
                        },
                        "output": ["LATENT"],
                    }
                }
            ).encode("utf-8")
        )

    @patch("urllib.request.urlopen")
    def test_list_samplers_returns_the_server_reported_names(self, mock_urlopen):
        mock_urlopen.return_value = self._ksampler_object_info_response(
            ["euler", "dpmpp_2m", "ddim"], ["normal", "karras"]
        )

        samplers = self.engine.list_samplers()

        self.assertEqual(samplers, ["euler", "dpmpp_2m", "ddim"])

    @patch("urllib.request.urlopen")
    def test_list_samplers_sends_get_request_to_ksampler_object_info(self, mock_urlopen):
        mock_urlopen.return_value = self._ksampler_object_info_response(["euler"], ["normal"])

        self.engine.list_samplers()

        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/object_info/KSampler"))
        self.assertEqual(sent_request.get_method(), "GET")

    @patch("urllib.request.urlopen")
    def test_list_samplers_raises_when_ksampler_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(json.dumps({}).encode("utf-8"))

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_samplers()

    @patch("urllib.request.urlopen")
    def test_list_samplers_raises_on_unexpected_shape(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps({"KSampler": {"input": {"required": {}}}}).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_samplers()

    @patch("urllib.request.urlopen")
    def test_list_samplers_raises_when_sampler_name_is_not_a_list(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps(
                {"KSampler": {"input": {"required": {"sampler_name": "not-a-list"}}}}
            ).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_samplers()

    @patch("urllib.request.urlopen")
    def test_list_samplers_raises_on_http_error(self, mock_urlopen):
        mock_urlopen.side_effect = _http_error(404, {"error": "not found"})

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_samplers()

    @patch("urllib.request.urlopen")
    def test_list_samplers_raises_when_server_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.URLError("Connection refused")

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_samplers()

    def test_list_samplers_raises_on_structurally_invalid_base_url(self):
        engine = ComfyUIEngine(base_url="")

        with self.assertRaises(ComfyUIEngineError):
            engine.list_samplers()

    @patch("urllib.request.urlopen")
    def test_list_samplers_forwards_a_custom_timeout_to_urlopen(self, mock_urlopen):
        # Mission 096: this instance's own self._timeout is typically
        # the long, generation-appropriate default (120.0s) — an
        # interactive "refresh" caller must be able to override it with
        # a short discovery-specific timeout instead (see
        # _request_json()'s own docstring).
        mock_urlopen.return_value = self._ksampler_object_info_response(["euler"], ["normal"])

        self.engine.list_samplers(timeout=5.0)

        self.assertEqual(mock_urlopen.call_args.kwargs.get("timeout"), 5.0)

    @patch("urllib.request.urlopen")
    def test_list_samplers_without_timeout_override_uses_the_instance_default(self, mock_urlopen):
        mock_urlopen.return_value = self._ksampler_object_info_response(["euler"], ["normal"])
        engine = ComfyUIEngine(timeout=42.0)

        engine.list_samplers()

        self.assertEqual(mock_urlopen.call_args.kwargs.get("timeout"), 42.0)


class ComfyUIEngineListSchedulersTest(unittest.TestCase):
    """
    Mission 096: list_schedulers() — same GET /object_info/KSampler
    mechanism as list_samplers() above, extracting the "scheduler"
    combo field instead of "sampler_name". Only the properties specific
    to this method are re-tested here; the shared error-handling
    machinery (_list_ksampler_combo_values()) is already exhaustively
    covered by ComfyUIEngineListSamplersTest above.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()

    @patch("urllib.request.urlopen")
    def test_list_schedulers_returns_the_server_reported_names(self, mock_urlopen):
        mock_urlopen.return_value = ComfyUIEngineListSamplersTest._ksampler_object_info_response(
            ["euler"], ["normal", "karras", "simple"]
        )

        schedulers = self.engine.list_schedulers()

        self.assertEqual(schedulers, ["normal", "karras", "simple"])

    @patch("urllib.request.urlopen")
    def test_list_schedulers_sends_get_request_to_ksampler_object_info(self, mock_urlopen):
        mock_urlopen.return_value = ComfyUIEngineListSamplersTest._ksampler_object_info_response(
            ["euler"], ["normal"]
        )

        self.engine.list_schedulers()

        sent_request = mock_urlopen.call_args[0][0]
        self.assertTrue(sent_request.full_url.endswith("/object_info/KSampler"))

    @patch("urllib.request.urlopen")
    def test_list_schedulers_raises_when_scheduler_field_missing(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            json.dumps(
                {"KSampler": {"input": {"required": {"sampler_name": [["euler"], {}]}}}}
            ).encode("utf-8")
        )

        with self.assertRaises(ComfyUIEngineError):
            self.engine.list_schedulers()


class ComfyUIEngineGenerateImageParametersTest(unittest.TestCase):
    """
    Mission 096: generate_image() forwards width/height/steps/cfg/
    sampler_name/scheduler/seed/negative_prompt to whichever workflow
    builder it chooses — width/height only reach the txt2img builder
    (build_img2img_workflow() has no such parameters, see
    MISSION_096.md section 3/10). Same mocked submit/history/view
    3-response pattern as ComfyUIEngineGenerateImageTest above.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)

    @staticmethod
    def _mock_three_responses(mock_urlopen):
        submit_response = _FakeResponse(
            json.dumps({"prompt_id": "abc-123", "number": 1, "node_errors": {}}).encode("utf-8")
        )
        history_response = _FakeResponse(
            json.dumps(
                {"abc-123": {"outputs": {"9": {"images": [{"filename": "r.png"}]}}}}
            ).encode("utf-8")
        )
        view_response = _FakeResponse(b"bytes")
        mock_urlopen.side_effect = [submit_response, history_response, view_response]

    def _submitted_workflow(self, mock_urlopen):
        submit_call_request = mock_urlopen.call_args_list[0][0][0]
        return json.loads(submit_call_request.data.decode("utf-8"))["prompt"]

    @patch("urllib.request.urlopen")
    def test_txt2img_path_forwards_width_and_height(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)

        self.engine.generate_image("a fox", self.tmp_dir, width=768, height=1024)

        workflow = self._submitted_workflow(mock_urlopen)
        self.assertEqual(workflow["5"]["inputs"], {"batch_size": 1, "height": 1024, "width": 768})

    @patch("urllib.request.urlopen")
    def test_txt2img_path_forwards_steps_cfg_sampler_scheduler_seed_negative_prompt(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)

        self.engine.generate_image(
            "a fox",
            self.tmp_dir,
            steps=33,
            cfg=6.5,
            sampler_name="dpmpp_2m",
            scheduler="karras",
            seed=999,
            negative_prompt="ugly, blurry",
        )

        workflow = self._submitted_workflow(mock_urlopen)
        ksampler_inputs = workflow["3"]["inputs"]
        self.assertEqual(ksampler_inputs["steps"], 33)
        self.assertEqual(ksampler_inputs["cfg"], 6.5)
        self.assertEqual(ksampler_inputs["sampler_name"], "dpmpp_2m")
        self.assertEqual(ksampler_inputs["scheduler"], "karras")
        self.assertEqual(ksampler_inputs["seed"], 999)
        self.assertEqual(workflow["7"]["inputs"]["text"], "ugly, blurry")

    @patch("urllib.request.urlopen")
    def test_img2img_path_never_forwards_width_or_height(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)
        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}

        # Would raise TypeError if generate_image() ever passed
        # width/height into build_img2img_workflow() — this call
        # succeeding at all is part of the assertion.
        self.engine.generate_image(
            "a fox", self.tmp_dir, reference_image=reference_image, width=768, height=1024
        )

        workflow = self._submitted_workflow(mock_urlopen)
        self.assertEqual(workflow["5"]["class_type"], "VAEEncode")
        self.assertNotIn("width", workflow["5"]["inputs"])
        self.assertNotIn("height", workflow["5"]["inputs"])

    @patch("urllib.request.urlopen")
    def test_img2img_path_forwards_steps_cfg_sampler_scheduler_seed_negative_prompt(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)
        reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}

        self.engine.generate_image(
            "a fox",
            self.tmp_dir,
            reference_image=reference_image,
            steps=28,
            cfg=5.0,
            sampler_name="ddim",
            scheduler="ddim_uniform",
            seed=555,
            negative_prompt="watermark",
        )

        workflow = self._submitted_workflow(mock_urlopen)
        ksampler_inputs = workflow["3"]["inputs"]
        self.assertEqual(ksampler_inputs["steps"], 28)
        self.assertEqual(ksampler_inputs["cfg"], 5.0)
        self.assertEqual(ksampler_inputs["sampler_name"], "ddim")
        self.assertEqual(ksampler_inputs["scheduler"], "ddim_uniform")
        self.assertEqual(ksampler_inputs["seed"], 555)
        self.assertEqual(workflow["7"]["inputs"]["text"], "watermark")

    @patch("urllib.request.urlopen")
    def test_omitted_new_parameters_reproduce_the_pre_mission_096_workflow(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)

        self.engine.generate_image("a fox", self.tmp_dir)

        workflow = self._submitted_workflow(mock_urlopen)
        self.assertEqual(workflow["5"]["inputs"], {"batch_size": 1, "height": 512, "width": 512})
        ksampler_inputs = workflow["3"]["inputs"]
        self.assertEqual(ksampler_inputs["steps"], 20)
        self.assertEqual(ksampler_inputs["cfg"], 8)
        self.assertEqual(ksampler_inputs["sampler_name"], "euler")
        self.assertEqual(ksampler_inputs["scheduler"], "normal")
        self.assertEqual(workflow["7"]["inputs"]["text"], "text, watermark")


class ComfyUIEngineOutputSizePlanTest(unittest.TestCase):
    """
    Mission 187: generate_image(size_plan=...) -- a custom plan adds the
    resize node before the VAE encoding, a reference-size plan (or none)
    leaves the graph untouched, width/height stay txt2img-only.
    """

    def setUp(self):
        self.engine = ComfyUIEngine()
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.reference_image = {"name": "portrait.png", "subfolder": "", "type": "input"}

    _mock_three_responses = staticmethod(
        ComfyUIEngineGenerateImageParametersTest._mock_three_responses
    )
    _submitted_workflow = ComfyUIEngineGenerateImageParametersTest._submitted_workflow

    def _generate(self, mock_urlopen, **kwargs):
        mock_urlopen.reset_mock()
        self._mock_three_responses(mock_urlopen)
        self.engine.generate_image(
            "a fox", self.tmp_dir, reference_image=self.reference_image, seed=1, **kwargs
        )
        return self._submitted_workflow(mock_urlopen)

    @patch("urllib.request.urlopen")
    def test_custom_crop_plan_inserts_the_resize_node_with_the_plan_size(self, mock_urlopen):
        plan = plan_custom_size(941, 1672, 832, 1216, "crop")

        workflow = self._generate(mock_urlopen, size_plan=plan)

        self.assertEqual(workflow["12"]["class_type"], "ImageScale")
        self.assertEqual(workflow["12"]["inputs"]["width"], 832)
        self.assertEqual(workflow["12"]["inputs"]["height"], 1216)
        self.assertEqual(workflow["12"]["inputs"]["crop"], "center")
        self.assertEqual(workflow["12"]["inputs"]["image"], ["10", 0])
        self.assertEqual(workflow["5"]["inputs"]["pixels"], ["12", 0])

    @patch("urllib.request.urlopen")
    def test_custom_stretch_plan_disables_the_crop(self, mock_urlopen):
        plan = plan_custom_size(941, 1672, 512, 512, "stretch")

        workflow = self._generate(mock_urlopen, size_plan=plan)

        self.assertEqual(workflow["12"]["inputs"]["crop"], "disabled")

    @patch("urllib.request.urlopen")
    def test_reference_size_plan_leaves_the_graph_exactly_as_without_a_plan(self, mock_urlopen):
        without_plan = self._generate(mock_urlopen)
        with_plan = self._generate(mock_urlopen, size_plan=plan_reference_mode(941, 1672))

        self.assertEqual(with_plan, without_plan)
        self.assertNotIn("12", with_plan)
        # The crop to a multiple of 8 is the VAE encoder's own, not a node.
        self.assertEqual(with_plan["5"]["inputs"]["pixels"], ["10", 0])

    @patch("urllib.request.urlopen")
    def test_width_and_height_arguments_still_never_reach_the_img2img_graph(self, mock_urlopen):
        plan = plan_custom_size(941, 1672, 832, 1216, "crop")

        workflow = self._generate(mock_urlopen, size_plan=plan, width=640, height=640)

        self.assertEqual(workflow["12"]["inputs"]["width"], 832)
        self.assertEqual(workflow["12"]["inputs"]["height"], 1216)
        self.assertNotIn("width", workflow["5"]["inputs"])

    @patch("urllib.request.urlopen")
    def test_a_plan_without_a_reference_is_ignored_by_the_txt2img_path(self, mock_urlopen):
        self._mock_three_responses(mock_urlopen)

        self.engine.generate_image(
            "a fox", self.tmp_dir, width=768, height=1024,
            size_plan=plan_custom_size(941, 1672, 512, 512, "crop"),
        )

        workflow = self._submitted_workflow(mock_urlopen)
        self.assertEqual(workflow["5"]["inputs"], {"batch_size": 1, "height": 1024, "width": 768})
        self.assertNotIn("12", workflow)


_TIMEOUT_SUFFIX = (
    " (request timed out). The Toolkit abandoned this request; "
    "whether ComfyUI is still processing it is unknown."
)
_BASE_URL = "http://127.0.0.1:8188"


class _ReadTimesOutResponse:
    """urlopen() succeeded (headers received) but reading the body raises the given error."""

    def __init__(self, error: BaseException):
        self._error = error
        self.read_calls = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.closed = True
        return False

    def read(self):
        self.read_calls += 1
        raise self._error


def _timeout_errors():
    """One fresh instance of every form in which urllib reports an expired delay."""
    return {
        "bare TimeoutError": TimeoutError("timed out"),
        "socket.timeout": socket.timeout("timed out"),
        "URLError wrapping a TimeoutError": urllib.error.URLError(TimeoutError("timed out")),
        "Windows 10060": TimeoutError(10060, "connection attempt failed"),
    }


def _not_timeout_errors():
    """Network failures that are not an expired delay and keep the 'unreachable' report."""
    return {
        "URLError with a text reason": urllib.error.URLError("Connection refused"),
        "URLError wrapping a refused connection": urllib.error.URLError(
            ConnectionRefusedError(10061, "refused")
        ),
        "connection reset": ConnectionResetError(10054, "reset"),
        "connection aborted": ConnectionAbortedError(10053, "aborted"),
        "name resolution": socket.gaierror(11001, "getaddrinfo failed"),
        "generic OSError": OSError("network down"),
        # Decided by type, never by text: a text reason is not a timeout.
        "URLError whose text reason is 'timed out'": urllib.error.URLError("timed out"),
        # No recursion into nested reasons (urllib never builds this one).
        "nested URLError": urllib.error.URLError(urllib.error.URLError(TimeoutError("timed out"))),
    }


class ComfyUIEngineTimeoutReportTest(unittest.TestCase):
    """
    An expired delay is reported as such, and every other network failure keeps
    the 'unreachable' report. The two places that used to group them are covered:
    the JSON requests (all go through _request_json) and the image download.
    Entirely simulated: urlopen is replaced, nothing is contacted.
    """

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self.image_path = str(Path(self.tmp_dir) / "reference.png")
        Path(self.image_path).write_bytes(b"placeholder image bytes")
        self.output_dir = str(Path(self.tmp_dir) / "output")
        Path(self.output_dir).mkdir()
        self.engine = ComfyUIEngine(base_url=_BASE_URL, timeout=600.0)

    def _json_calls(self):
        # (label, call, target named in the message)
        return [
            ("submit", lambda e: e.submit({"1": {}}, "client"), "/prompt"),
            ("wait_for_result", lambda e: e.wait_for_result("abc", poll_interval=0), "/history/abc"),
            ("upload_image", lambda e: e.upload_image(self.image_path), "/upload/image"),
            ("list_checkpoints", lambda e: e.list_checkpoints(), "/object_info/CheckpointLoaderSimple"),
            ("list_loras", lambda e: e.list_loras(), "/object_info/LoraLoader"),
            ("list_samplers", lambda e: e.list_samplers(), "/object_info/KSampler"),
            ("list_schedulers", lambda e: e.list_schedulers(), "/object_info/KSampler"),
            ("check_connection", lambda e: e.check_connection(), "/object_info/CheckpointLoaderSimple"),
        ]

    def _download(self, engine=None):
        return (engine or self.engine).download_output("out.png", "", "output", self.output_dir)

    # --- an expired delay ------------------------------------------------

    def test_an_expired_delay_is_reported_as_such_on_every_json_request(self):
        for call_label, call, target in self._json_calls():
            for error_label, error in _timeout_errors().items():
                with self.subTest(call=call_label, error=error_label):
                    with patch("urllib.request.urlopen", side_effect=error) as mock_urlopen:
                        with self.assertRaises(ComfyUIEngineError) as context:
                            call(self.engine)

                    self.assertEqual(
                        str(context.exception),
                        f"ComfyUI did not respond within 600 s for {target}" + _TIMEOUT_SUFFIX,
                    )
                    self.assertIs(context.exception.__cause__, error)
                    # No automatic second attempt: no duplicate submission.
                    self.assertEqual(mock_urlopen.call_count, 1)

    def test_an_expired_delay_is_reported_as_such_when_downloading_the_image(self):
        for error_label, error in _timeout_errors().items():
            with self.subTest(error=error_label):
                with patch("urllib.request.urlopen", side_effect=error) as mock_urlopen:
                    with self.assertRaises(ComfyUIEngineError) as context:
                        self._download()

                self.assertEqual(
                    str(context.exception),
                    "ComfyUI did not respond within 600 s for /view (out.png)" + _TIMEOUT_SUFFIX,
                )
                self.assertIs(context.exception.__cause__, error)
                self.assertEqual(mock_urlopen.call_count, 1)
                # Nothing is written when the image never arrived.
                self.assertEqual(list(Path(self.output_dir).iterdir()), [])

    def test_an_expired_delay_while_reading_the_response_is_reported_as_such_on_every_json_request(self):
        # urlopen() itself succeeds (the status line and headers arrived); the
        # delay expires later, in response.read() -- the bare TimeoutError case.
        for call_label, call, target in self._json_calls():
            for error_label, error in _timeout_errors().items():
                if error_label == "URLError wrapping a TimeoutError":
                    continue  # urllib wraps only while connecting or sending, never while reading
                with self.subTest(call=call_label, error=error_label):
                    response = _ReadTimesOutResponse(error)
                    with patch("urllib.request.urlopen", return_value=response) as mock_urlopen:
                        with self.assertRaises(ComfyUIEngineError) as context:
                            call(self.engine)

                    self.assertEqual(
                        str(context.exception),
                        f"ComfyUI did not respond within 600 s for {target}" + _TIMEOUT_SUFFIX,
                    )
                    self.assertIs(context.exception.__cause__, error)
                    self.assertEqual(response.read_calls, 1)
                    self.assertTrue(response.closed)
                    self.assertEqual(mock_urlopen.call_count, 1)

    def test_an_expired_delay_while_reading_the_image_is_reported_as_such_and_writes_nothing(self):
        for error_label, error in _timeout_errors().items():
            if error_label == "URLError wrapping a TimeoutError":
                continue  # urllib wraps only while connecting or sending, never while reading
            with self.subTest(error=error_label):
                response = _ReadTimesOutResponse(error)
                with patch("urllib.request.urlopen", return_value=response) as mock_urlopen:
                    with self.assertRaises(ComfyUIEngineError) as context:
                        self._download()

                self.assertEqual(
                    str(context.exception),
                    "ComfyUI did not respond within 600 s for /view (out.png)" + _TIMEOUT_SUFFIX,
                )
                self.assertIs(context.exception.__cause__, error)
                self.assertEqual(response.read_calls, 1)
                self.assertTrue(response.closed)
                self.assertEqual(mock_urlopen.call_count, 1)
                # A partly received image is never kept: nothing is written.
                self.assertEqual(list(Path(self.output_dir).iterdir()), [])

    def test_the_message_names_the_delay_actually_used(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(ComfyUIEngineError) as short_call:
                self.engine.check_connection(timeout=5.0)
            with self.assertRaises(ComfyUIEngineError) as fractional_call:
                self.engine.list_samplers(timeout=0.5)
            with self.assertRaises(ComfyUIEngineError) as instance_delay:
                ComfyUIEngine(base_url=_BASE_URL, timeout=120.0).submit({"1": {}}, "client")
            with self.assertRaises(ComfyUIEngineError) as download_delay:
                self._download(ComfyUIEngine(base_url=_BASE_URL, timeout=120.0))

        self.assertIn("did not respond within 5 s for /object_info/CheckpointLoaderSimple", str(short_call.exception))
        self.assertIn("did not respond within 0.5 s for /object_info/KSampler", str(fractional_call.exception))
        self.assertIn("did not respond within 120 s for /prompt", str(instance_delay.exception))
        self.assertIn("did not respond within 120 s for /view (out.png)", str(download_delay.exception))

    def test_an_expired_delay_never_claims_more_than_it_knows(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(ComfyUIEngineError) as context:
                self.engine.submit({"1": {}}, "client")

        message = str(context.exception)
        self.assertIn("unknown", message)
        self.assertNotIn("unreachable", message)
        self.assertNotIn("stopped", message)

    # --- everything else keeps its report -------------------------------

    def test_other_network_failures_are_still_reported_as_unreachable(self):
        calls = [(label, call) for label, call, _target in self._json_calls()]
        calls.append(("download_output", lambda e: self._download(e)))

        for error_label in _not_timeout_errors():
            for call_label, call in calls:
                error = _not_timeout_errors()[error_label]
                with self.subTest(error=error_label, call=call_label):
                    with patch("urllib.request.urlopen", side_effect=error):
                        with self.assertRaises(ComfyUIEngineError) as context:
                            call(self.engine)

                    self.assertEqual(
                        str(context.exception),
                        f"ComfyUI server unreachable at {_BASE_URL}: {error}",
                    )
                    self.assertIs(context.exception.__cause__, error)

    def test_http_errors_keep_their_own_report_whatever_the_status(self):
        for status in (408, 500, 504):
            with self.subTest(status=status, call="json"):
                with patch("urllib.request.urlopen", side_effect=_http_error(status, {"error": "boom"})):
                    with self.assertRaises(ComfyUIEngineError) as context:
                        self.engine.submit({"1": {}}, "client")

                self.assertIn(f"HTTP {status}", str(context.exception))
                self.assertNotIn("did not respond", str(context.exception))
                self.assertNotIn("unreachable", str(context.exception))

            with self.subTest(status=status, call="download"):
                with patch("urllib.request.urlopen", side_effect=_http_error(status, {})):
                    with self.assertRaises(ComfyUIEngineError) as context:
                        self._download()

                self.assertEqual(
                    str(context.exception), f"ComfyUI returned HTTP {status} for /view (out.png)"
                )

    def test_the_other_incidents_keep_their_messages(self):
        with self.subTest(incident="invalid JSON"):
            with patch("urllib.request.urlopen", return_value=_FakeResponse(b"not json at all")):
                with self.assertRaises(ComfyUIEngineError) as context:
                    self.engine.submit({"1": {}}, "client")
            self.assertNotIn("did not respond", str(context.exception))
            self.assertNotIn("unreachable", str(context.exception))

        with self.subTest(incident="waiting ceiling"):
            # The ceiling of wait_for_result() is not a request delay: its own
            # message is unchanged, and it comes from the engine's clock.
            engine = ComfyUIEngine(base_url=_BASE_URL, timeout=0.0)
            with patch("urllib.request.urlopen", return_value=_FakeResponse(b"{}")):
                with self.assertRaises(ComfyUIEngineError) as context:
                    engine.wait_for_result("abc", poll_interval=0)
            self.assertEqual(str(context.exception), "Timed out waiting for ComfyUI result for prompt abc")

        with self.subTest(incident="structurally invalid base URL"):
            with self.assertRaises(ComfyUIEngineError):
                ComfyUIEngine(base_url="").list_checkpoints()

    def test_the_classification_reads_the_type_never_the_text(self):
        # A TimeoutError is a delay whatever it says; a text reason that says
        # "timed out" is not one.
        self.assertTrue(ComfyUIEngine._is_timeout(TimeoutError("anything")))
        self.assertTrue(ComfyUIEngine._is_timeout(urllib.error.URLError(TimeoutError())))
        self.assertFalse(ComfyUIEngine._is_timeout(urllib.error.URLError("timed out")))
        self.assertFalse(ComfyUIEngine._is_timeout(OSError("timed out")))
        self.assertFalse(ComfyUIEngine._is_timeout(ConnectionRefusedError("refused")))


if __name__ == "__main__":
    unittest.main()
