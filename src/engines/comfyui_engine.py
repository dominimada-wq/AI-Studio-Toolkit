"""
Minimal HTTP client for a ComfyUI instance's own API (POST /prompt,
GET /history/{id}, GET /view — see
docs.comfy.org/development/comfyui-server/comms_routes). ComfyUIEngine
only speaks this generic protocol: submit an opaque API-format
workflow dict, wait for its result, download a named output. It never
inspects or assumes what a workflow's nodes do internally — a local
checkpoint, a LoRA, or a cloud-backed node such as a Gemini/GPT Image
wrapper — because ComfyUI's own execution API makes no such
distinction either (confirmed in Mission 012's architectural audit and
its local/cloud supplement). This is what keeps the boundary
"AI Studio Toolkit -> ComfyUI" rather than
"AI Studio Toolkit -> a particular model/provider".

base_url defaults to a local instance (127.0.0.1:8188) because that is
Mission 012's verified use case, not because the class assumes
locality — the same protocol applies to any reachable ComfyUI
instance, local or remote.

No WebSocket: progress is observed by polling GET /history/{prompt_id}
until the result appears or a timeout elapses, avoiding a dependency
on a WebSocket client library for this first mission.
"""

import errno
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

from src.engines.output_size_plan import SIZE_MODE_CUSTOM, OutputSizePlan

# Mission 023: graph construction (node IDs, class_type, connections)
# lives in src/engines/workflows/ — this module only re-exports the
# names that were historically importable from here
# (DEMO_CHECKPOINT_NAME, and build_demo_workflow renamed
# build_txt2img_workflow), so existing import sites keep working, and
# adds build_img2img_workflow for generate_image()'s new reference
# path below. Neither this import nor generate_image() give
# ComfyUIEngine's transport primitives (submit/wait_for_result/
# download_output/upload_image) any knowledge of graph content.
from src.engines.workflows.comfyui_workflows import (
    DEFAULT_CFG,
    DEFAULT_HEIGHT,
    DEFAULT_IMG2IMG_DENOISE,
    DEFAULT_NEGATIVE_PROMPT,
    DEFAULT_SAMPLER_NAME,
    DEFAULT_SCHEDULER,
    DEFAULT_STEPS,
    DEFAULT_WIDTH,
    DEMO_CHECKPOINT_NAME,
    build_img2img_workflow,
    build_txt2img_workflow,
)


# Total number of local names download_output() tries before giving up.
_OUTPUT_NAME_ATTEMPTS = 8


def _attach_note(error: BaseException, note: str) -> None:
    """
    Best-effort enrichment of an error that is already being handled.
    Exception.add_note() only exists from Python 3.11: when it is
    unavailable, or when looking it up or calling it fails with an
    ordinary exception, the note is simply dropped, so an ordinary
    problem with a note neither replaces the initial error nor
    prevents the cleanup that follows it. Interruptions
    (KeyboardInterrupt, SystemExit, ...) are not intercepted here.
    """
    try:
        add_note = getattr(error, "add_note", None)
        if callable(add_note):
            add_note(note)
    except Exception:
        pass


class ComfyUIEngineError(Exception):
    """Raised on any ComfyUI protocol/communication failure."""


class ComfyUIUnexpectedResponseError(Exception):
    """
    Raised by ComfyUIEngine.list_checkpoints() when ComfyUI answered with valid
    JSON whose root is not an object. Deliberately NOT a ComfyUIEngineError:
    check_connection() is built on list_checkpoints(), and a caller that reads
    ComfyUIEngineError as "nothing usable answers on this port" (the pre-start
    check, which then launches a server) must not read a response that did
    arrive as that.
    """


class ComfyUIEngine:
    """
    Generic ComfyUI protocol client (Infrastructure layer). Imports
    nothing from the Domain layer and returns no Domain object — only
    plain str/dict data, per CLAUDE.md's "Infrastructure ignorant le
    Domain" rule. The caller (a future Manager) decides what to do
    with the returned file path, including whether/how it becomes a
    Domain Image — that ownership decision is deliberately not made
    here (Mission 011's Workspace.images/Dataset.images pools require
    an active Workspace/Dataset context this class does not have).
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8188", timeout: float = 120.0):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def submit(self, workflow: dict, client_id: str) -> str:
        """
        POST /prompt with {"prompt": workflow, "client_id": client_id}
        — the exact body ComfyUI's API expects. Returns the prompt_id
        ComfyUI assigns to this submission. Raises ComfyUIEngineError
        if the server is unreachable, the response is not valid JSON,
        or ComfyUI rejects the workflow (no prompt_id in the
        response — e.g. a validation error).
        """
        body = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
        request = urllib.request.Request(
            f"{self._base_url}/prompt",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        data = self._request_json(request)

        prompt_id = data.get("prompt_id")
        if not prompt_id:
            raise ComfyUIEngineError(f"ComfyUI rejected the workflow: {data}")

        return prompt_id

    def wait_for_result(self, prompt_id: str, poll_interval: float = 1.0) -> dict:
        """
        Polls GET /history/{prompt_id} until ComfyUI reports at least
        one exploitable image output for this prompt, or self._timeout
        (set at construction) elapses. An entry with no "outputs", an
        empty "outputs", a node with no "images", an empty "images"
        list, or an image reference missing a usable "filename" are
        all treated as not-yet-exploitable and keep polling — not as
        success. Returns the "outputs" mapping (node_id -> node output
        dict) exactly as ComfyUI's history entry contains it, once
        exploitable. Raises ComfyUIEngineError on timeout or on any
        communication/protocol failure.

        Mission 150: each entry's own "status" (ComfyUI's
        ExecutionStatus, e.g. {"status_str": "success"|"error",
        "completed": bool, "messages": [[event_name, data], ...]}) is
        now checked for an explicit "error" before the image-based
        check above — a genuine node crash is reported immediately via
        ComfyUIEngineError instead of being masked behind the generic
        timeout for the full self._timeout duration. This takes
        priority even if "outputs" already carries an exploitable
        image (an upstream node can succeed and be cached before a
        later node crashes; the graph as a whole never reached its
        intended result). The success path above is unchanged and
        remains independent of "status" entirely — a "success" value,
        an absent/malformed "status", or an unrecognized status_str
        are all still resolved purely by the pre-existing image check,
        so a response from a ComfyUI version/fork with no "status"
        field at all keeps working exactly as before. See
        _comfyui_execution_error_message() for the fully defensive
        extraction of a useful message from "status".
        """
        deadline = time.monotonic() + self._timeout

        while True:
            request = urllib.request.Request(f"{self._base_url}/history/{prompt_id}", method="GET")
            data = self._request_json(request)

            entry = data.get(prompt_id) if isinstance(data, dict) else None
            if isinstance(entry, dict):
                error_message = self._comfyui_execution_error_message(entry.get("status"), prompt_id)
                if error_message is not None:
                    raise ComfyUIEngineError(error_message)

                if entry.get("outputs") and self._first_image_reference(entry["outputs"]) is not None:
                    return entry["outputs"]

            if time.monotonic() >= deadline:
                raise ComfyUIEngineError(f"Timed out waiting for ComfyUI result for prompt {prompt_id}")

            time.sleep(poll_interval)

    @staticmethod
    def _comfyui_execution_error_message(status, prompt_id: str) -> Optional[str]:
        """
        Mission 150: returns a ready-to-raise message when `status` (a
        history entry's own "status" field) represents an explicit
        terminal ComfyUI execution error, or None for every other
        shape — a missing/non-dict status, a status_str other than
        exactly "error" (including "success", an unrecognized value,
        or a missing status_str), all return None so the caller keeps
        polling exactly as before this mission. Once status_str ==
        "error" is confirmed, this method never raises and always
        resolves to *some* message: "messages" (and each entry inside
        it, and that entry's own "data") may be missing or an
        unexpected shape without ever causing an AttributeError/
        TypeError/IndexError here — malformed pieces are simply
        skipped, falling through to a short generic fallback that
        still names prompt_id.

        The first "execution_error" entry found (ComfyUI's own detail
        for a genuine node crash: node_type + exception_message, among
        other fields this deliberately never surfaces — see below) is
        preferred; failing that, the first "execution_interrupted"
        entry (an execution stopped by ComfyUI's own /interrupt,
        called by anything outside this Toolkit's own request — never
        presented as a node crash, since ComfyUI's execution.py sets
        the exact same status_str "error" for both). Neither
        "traceback", "current_inputs" nor "current_outputs" — both
        potentially large debug payloads ComfyUI's execution_error
        message also carries — are ever read here.
        """
        if not isinstance(status, dict):
            return None

        if status.get("status_str") != "error":
            return None

        messages = status.get("messages")
        if not isinstance(messages, list):
            messages = []

        execution_error_data = None
        execution_interrupted_data = None
        for message in messages:
            if not isinstance(message, (list, tuple)) or len(message) != 2:
                continue
            event_name, data = message
            if not isinstance(data, dict):
                continue
            if event_name == "execution_error" and execution_error_data is None:
                execution_error_data = data
            elif event_name == "execution_interrupted" and execution_interrupted_data is None:
                execution_interrupted_data = data

        if execution_error_data is not None:
            node_type = execution_error_data.get("node_type")
            exception_message = execution_error_data.get("exception_message")
            if node_type and exception_message:
                return f"ComfyUI execution failed on node '{node_type}': {exception_message}"
            if exception_message:
                return f"ComfyUI execution failed: {exception_message}"
            if node_type:
                return f"ComfyUI execution failed on node '{node_type}'"
            return f"ComfyUI reported an execution error for prompt {prompt_id}"

        if execution_interrupted_data is not None:
            node_type = execution_interrupted_data.get("node_type")
            if node_type:
                return f"ComfyUI execution was interrupted on node '{node_type}'"
            return "ComfyUI execution was interrupted"

        return f"ComfyUI reported an execution error for prompt {prompt_id}"

    def download_output(self, filename: str, subfolder: str, type_: str, output_directory: str) -> str:
        """
        GET /view?filename=&subfolder=&type= — the exact query
        parameters ComfyUI's /view endpoint expects — and writes the
        returned bytes into output_directory under a new local name.
        Returns the written file's path.

        The local name never depends on filename, subfolder or type_:
        it is a fresh random hexadecimal identifier plus an extension
        taken from the image signature of the received bytes (png, jpg
        or webp; png when none matches). The remote name and location
        parameters are therefore never reused locally, and two
        downloads never share a name; only the extension depends on
        what the server sent. The bytes are written unchanged. The
        file is created exclusively and
        never replaces an existing entry; only a name that is already
        taken (FileExistsError) leads to a new identifier, at most
        _OUTPUT_NAME_ATTEMPTS names in total, after which a
        FileExistsError is raised. See _write_new_output_file() for the
        error and cleanup contract.

        Raises ComfyUIEngineError on any communication failure; a
        missing/unwritable output_directory raises the normal OSError,
        left uncaught (a local filesystem precondition, not a ComfyUI
        protocol error).
        """
        query = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": type_})
        request = urllib.request.Request(f"{self._base_url}/view?{query}", method="GET")

        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                image_bytes = response.read()
        except urllib.error.HTTPError as error:
            raise ComfyUIEngineError(f"ComfyUI returned HTTP {error.code} for /view ({filename})") from error
        except (urllib.error.URLError, OSError) as error:
            if self._is_timeout(error):
                raise ComfyUIEngineError(
                    self._timeout_message(self._timeout, f"/view ({filename})")
                ) from error
            raise ComfyUIEngineError(f"ComfyUI server unreachable at {self._base_url}: {error}") from error

        return self._write_new_output_file(image_bytes, output_directory)

    @staticmethod
    def _guess_image_extension(image_bytes: bytes) -> str:
        """
        File extension from the image signature only: png, jpg or webp,
        and png when the bytes match none of them. This only names the
        file; it neither validates nor transforms the image.
        """
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "png"
        if image_bytes.startswith(b"\xff\xd8"):
            return "jpg"
        if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
            return "webp"
        return "png"

    @staticmethod
    def _write_new_output_file(image_bytes: bytes, output_directory: str) -> str:
        """
        Creates a new file named <uuid4 hex>.<extension> in
        output_directory with mode "xb" and writes image_bytes into it.

        Only FileExistsError on creation allows another name, up to
        _OUTPUT_NAME_ATTEMPTS names in total; exhausting them raises
        FileExistsError (chained to the last collision). Every other
        error raised while creating the file propagates unchanged and
        nothing is removed, since nothing was created. Once the file
        exists, a failure while writing or closing it removes that file
        - and only that file - on a best-effort basis. For the ordinary
        errors handled here the initial error is the one raised: a
        failure to close after a failed write, or to remove the file,
        is recorded on it as a note when the interpreter supports
        Exception.add_note(), and is otherwise dropped. This priority
        is not claimed against interruptions (KeyboardInterrupt,
        SystemExit, ...): one that arrives while an error is being
        handled propagates as it is, although the removal of the file
        is still attempted.

        There is no guarantee against someone replacing the directory
        or the created entry concurrently (for instance between the
        close and the removal), nor against an output_directory that is
        itself a link or junction, restrictive permissions, antivirus
        interference, a file system without exclusive creation or a
        network share.
        """
        extension = ComfyUIEngine._guess_image_extension(image_bytes)
        directory = Path(output_directory)
        last_collision = None

        for _ in range(_OUTPUT_NAME_ATTEMPTS):
            destination = directory / f"{uuid.uuid4().hex}.{extension}"
            try:
                file = open(destination, "xb")
            except FileExistsError as error:
                last_collision = error
                continue

            try:
                # No "with": leaving a with-block after a failed write
                # could replace the write error by a close error.
                try:
                    file.write(image_bytes)
                except BaseException as write_error:
                    try:
                        file.close()
                    except Exception as close_error:
                        _attach_note(
                            write_error,
                            f"closing {destination} after the write failure also failed: {close_error!r}",
                        )
                    raise
                file.close()
            except BaseException as error:
                try:
                    os.unlink(destination)
                except OSError as cleanup_error:
                    _attach_note(
                        error,
                        f"removing {destination} after the failure also failed: {cleanup_error!r}",
                    )
                raise

            return str(destination)

        raise FileExistsError(
            errno.EEXIST,
            f"no free local name after {_OUTPUT_NAME_ATTEMPTS} attempts in {directory}",
        ) from last_collision

    def upload_image(self, file_path: str, subfolder: str = "", overwrite: bool = False) -> dict:
        """
        POST /upload/image — uploads a local file to the ComfyUI instance
        so it becomes referenceable by a future workflow's LoadImage node
        (Mission 021: transport only, no workflow node is built here).

        Pure transport primitive: this method knows nothing about why a
        file is being uploaded — a portrait, a character reference sheet,
        a clothing image, an environment, a pose, or any other future
        role — that decision belongs to a future orchestration layer, not
        to ComfyUIEngine. No upload-related state is kept on self, so
        calling this method once, twice, or N times for N independent
        local images is always safe — nothing here assumes a single
        reference image, and nothing needs to change here to support
        that future need.

        type is deliberately not exposed as a parameter: it is always
        sent as "input", the only directory a LoadImage node reads from
        — the one value with a real, already-motivated consumer today.
        Extending this additively (an optional type_ parameter) remains
        possible later if "output"/"temp" become genuinely needed, same
        pattern as checkpoint_name being added to generate_image() in
        Mission 013.

        Raises FileNotFoundError/OSError uncaught if file_path does not
        exist or cannot be read — a local filesystem precondition, not a
        ComfyUI protocol error, same convention already used by
        download_output() for output_directory. Raises
        ComfyUIEngineError for any network/HTTP/JSON failure (via
        _request_json(), unchanged), or if a syntactically valid JSON
        response does not carry the three fields (non-empty str "name",
        str "subfolder", non-empty str "type") ComfyUI's own upload
        contract always returns together on success — verified against
        server.py's image_upload(): resp = {"name": ..., "subfolder":
        ..., "type": ...}.
        """
        image_bytes = Path(file_path).read_bytes()
        filename = Path(file_path).name
        content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"

        boundary = uuid.uuid4().hex

        body = bytearray()
        body += f"--{boundary}\r\n".encode("utf-8")
        body += (
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        body += image_bytes
        body += b"\r\n"

        for field_name, field_value in (("type", "input"), ("subfolder", subfolder)):
            body += f"--{boundary}\r\n".encode("utf-8")
            body += f'Content-Disposition: form-data; name="{field_name}"\r\n\r\n'.encode("utf-8")
            body += f"{field_value}\r\n".encode("utf-8")

        if overwrite:
            body += f"--{boundary}\r\n".encode("utf-8")
            body += 'Content-Disposition: form-data; name="overwrite"\r\n\r\n'.encode("utf-8")
            body += "true\r\n".encode("utf-8")

        body += f"--{boundary}--\r\n".encode("utf-8")

        request = urllib.request.Request(
            f"{self._base_url}/upload/image",
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )

        data = self._request_json(request)

        name = data.get("name")
        response_subfolder = data.get("subfolder")
        response_type = data.get("type")

        valid = (
            isinstance(name, str) and name
            and isinstance(response_subfolder, str)
            and isinstance(response_type, str) and response_type
        )
        if not valid:
            raise ComfyUIEngineError(f"ComfyUI upload response is structurally invalid: {data}")

        return {"name": name, "subfolder": response_subfolder, "type": response_type}

    def list_checkpoints(self, timeout: Optional[float] = None) -> list[str]:
        """
        GET /object_info/CheckpointLoaderSimple (Mission 025) — asks the
        running ComfyUI server which checkpoints it can actually load,
        rather than guessing a local folder layout. ComfyUI resolves
        this list itself from however its own configuration is set up
        (a plain local models/checkpoints/ folder, or additional/
        shared paths declared through its own extra_model_paths/
        shared_models.yaml mechanism, as used by ComfyUI Desktop) —
        this method never inspects a filesystem and never assumes a
        particular installation layout.

        Returns only the checkpoint names (list[str]) extracted from
        ComfyUI's response, never the raw object_info structure ComfyUI
        actually returns — callers get a UI-agnostic,
        ComfyUI-response-agnostic list, same convention as
        upload_image() returning a small plain dict rather than
        whatever extra fields a real server response might carry.

        Raises ComfyUIEngineError on any communication failure (server
        unreachable, malformed base URL, invalid JSON) or if the
        response does not carry the exact shape documented by
        ComfyUI's own /object_info/<node_class> contract for
        CheckpointLoaderSimple (verified against Mission 012's manual
        smoke test) — never returns a partial/guessed list.

        If the response is valid JSON whose root is not an object, raises
        ComfyUIUnexpectedResponseError instead -- deliberately not a
        ComfyUIEngineError, so that check_connection() keeps that case apart
        from "nothing usable answers here".

        timeout (Mission 108) is forwarded to _request_json() as a
        per-call override — same rationale as list_samplers()/
        list_schedulers() (Mission 096): this instance is typically
        configured with a long, generation-appropriate timeout (120.0s
        default), far too long for an interactive "refresh" discovery
        UX. None (default) keeps every pre-existing caller using
        self._timeout unchanged.
        """
        try:
            request = urllib.request.Request(
                f"{self._base_url}/object_info/CheckpointLoaderSimple", method="GET"
            )
            data = self._request_json(request, timeout=timeout)
        except ValueError as error:
            # urlopen() raises a bare ValueError (not URLError/OSError)
            # for a structurally invalid URL (e.g. an empty/malformed
            # base_url) — _request_json()'s except clause only covers
            # communication failures against an otherwise well-formed
            # URL, so this narrower case is handled here rather than
            # widening that shared method's behavior for every other
            # caller (submit/wait_for_result/download_output).
            raise ComfyUIEngineError(f"ComfyUI base URL is invalid: {self._base_url!r}") from error

        if not isinstance(data, dict):
            raise ComfyUIUnexpectedResponseError(
                f"ComfyUI's response is not a JSON object (got {type(data).__name__})"
            )

        node_info = data.get("CheckpointLoaderSimple")
        if not isinstance(node_info, dict):
            raise ComfyUIEngineError(
                f"ComfyUI's response carries no CheckpointLoaderSimple info: {data}"
            )

        try:
            checkpoint_names = node_info["input"]["required"]["ckpt_name"][0]
        except (KeyError, IndexError, TypeError) as error:
            raise ComfyUIEngineError(
                f"ComfyUI's CheckpointLoaderSimple info has an unexpected shape: {node_info}"
            ) from error

        if not isinstance(checkpoint_names, list):
            raise ComfyUIEngineError(f"ComfyUI's checkpoint list is not a list: {checkpoint_names!r}")

        return [name for name in checkpoint_names if isinstance(name, str)]

    def list_loras(self) -> list[str]:
        """
        GET /object_info/LoraLoader (Mission 059) — same mechanism as
        list_checkpoints() above, one node class earlier: asks the
        running ComfyUI server which LoRA it can actually load (its own
        models/loras/ folder, plus anything reachable through its own
        extra_model_paths/shared_models.yaml configuration), never a
        guessed local layout, and never anything from this
        application's own Workspace/LoRA.files — that mapping does not
        exist (see ApplicationSettings.comfyui_lora_name).

        Returns only the LoRA names (list[str]), same UI-agnostic,
        ComfyUI-response-agnostic convention as list_checkpoints().
        Raises ComfyUIEngineError on any communication failure or if
        the response does not carry the exact shape documented by
        ComfyUI's own /object_info/<node_class> contract for
        LoraLoader — never returns a partial/guessed list.
        """
        try:
            request = urllib.request.Request(
                f"{self._base_url}/object_info/LoraLoader", method="GET"
            )
            data = self._request_json(request)
        except ValueError as error:
            raise ComfyUIEngineError(f"ComfyUI base URL is invalid: {self._base_url!r}") from error

        # A root that is not an object carries no node info either.
        node_info = data.get("LoraLoader") if isinstance(data, dict) else None
        if not isinstance(node_info, dict):
            raise ComfyUIEngineError(
                f"ComfyUI's response carries no LoraLoader info: {data}"
            )

        try:
            lora_names = node_info["input"]["required"]["lora_name"][0]
        except (KeyError, IndexError, TypeError) as error:
            raise ComfyUIEngineError(
                f"ComfyUI's LoraLoader info has an unexpected shape: {node_info}"
            ) from error

        if not isinstance(lora_names, list):
            raise ComfyUIEngineError(f"ComfyUI's LoRA list is not a list: {lora_names!r}")

        return [name for name in lora_names if isinstance(name, str)]

    def check_connection(self, timeout: Optional[float] = None) -> bool:
        """
        Mission 112: an explicit, reusable application-level reachability
        check — a thin wrapper around list_checkpoints() rather than a
        new HTTP path, so it inherits the exact same GET
        /object_info/CheckpointLoaderSimple call and structural response
        validation (never a bare port/socket test). Returns True on any
        structurally valid response, including an empty checkpoint list
        (joignable and correctly configured is not the same claim as
        "has checkpoints"). On failure, ComfyUIEngineError propagates
        unchanged — never swallowed into a bare False — so a caller
        (e.g. SettingsPage) keeps the exact diagnostic already carried by
        the exception (base URL, underlying reason).
        """
        self.list_checkpoints(timeout=timeout)
        return True

    def _list_ksampler_combo_values(self, field_name: str, timeout: Optional[float] = None) -> list[str]:
        """
        Mission 096: shared GET /object_info/KSampler primitive behind
        list_samplers()/list_schedulers() below — same mechanism as
        list_checkpoints()/list_loras() above, one call fetches both
        combo fields ("sampler_name"/"scheduler") since they live on the
        same node, so each public method only extracts its own field
        rather than issuing two separate HTTP requests.

        timeout (Mission 096) is forwarded to _request_json() as a
        per-call override — this instance is typically the one already
        configured for real generation (120.0s default, see __init__),
        far too long for an interactive "refresh" discovery UX; a caller
        such as InferencePage passes its own short discovery timeout
        instead of being stuck waiting on the generation timeout for a
        server that turns out to be unreachable.
        """
        try:
            request = urllib.request.Request(
                f"{self._base_url}/object_info/KSampler", method="GET"
            )
            data = self._request_json(request, timeout=timeout)
        except ValueError as error:
            raise ComfyUIEngineError(f"ComfyUI base URL is invalid: {self._base_url!r}") from error

        # A root that is not an object carries no node info either.
        node_info = data.get("KSampler") if isinstance(data, dict) else None
        if not isinstance(node_info, dict):
            raise ComfyUIEngineError(f"ComfyUI's response carries no KSampler info: {data}")

        try:
            values = node_info["input"]["required"][field_name][0]
        except (KeyError, IndexError, TypeError) as error:
            raise ComfyUIEngineError(
                f"ComfyUI's KSampler info has an unexpected shape: {node_info}"
            ) from error

        if not isinstance(values, list):
            raise ComfyUIEngineError(f"ComfyUI's {field_name} list is not a list: {values!r}")

        return [value for value in values if isinstance(value, str)]

    def list_samplers(self, timeout: Optional[float] = None) -> list[str]:
        """
        GET /object_info/KSampler (Mission 096) — asks the running
        ComfyUI server which sampler_name values its own KSampler node
        actually accepts, same mechanism and same UI-agnostic,
        ComfyUI-response-agnostic convention as list_checkpoints()/
        list_loras() above — never a list hardcoded in this codebase
        (see MISSION_096.md section 6). Raises ComfyUIEngineError on any
        communication failure or unexpected response shape, never a
        partial/guessed list. timeout: see _list_ksampler_combo_values().
        """
        return self._list_ksampler_combo_values("sampler_name", timeout=timeout)

    def list_schedulers(self, timeout: Optional[float] = None) -> list[str]:
        """
        GET /object_info/KSampler (Mission 096) — same call and
        convention as list_samplers() above, extracting the "scheduler"
        combo field instead of "sampler_name".
        """
        return self._list_ksampler_combo_values("scheduler", timeout=timeout)

    def generate_image(
        self,
        prompt_text: str,
        output_directory: str,
        checkpoint_name: str = DEMO_CHECKPOINT_NAME,
        reference_image: Optional[dict] = None,
        denoise: float = DEFAULT_IMG2IMG_DENOISE,
        lora_name: str = "",
        lora_strength: float = 1.0,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        steps: int = DEFAULT_STEPS,
        cfg: float = DEFAULT_CFG,
        sampler_name: str = DEFAULT_SAMPLER_NAME,
        scheduler: str = DEFAULT_SCHEDULER,
        seed: Optional[int] = None,
        negative_prompt: str = DEFAULT_NEGATIVE_PROMPT,
        size_plan: Optional[OutputSizePlan] = None,
    ) -> str:
        """
        Convenience method — chooses which graph to submit based on
        reference_image, waits for it, downloads the first image found
        in the result. Built entirely on
        submit()/wait_for_result()/download_output() via
        _submit_and_download(): each graph's shape (checkpoint,
        sampler, nodes...) belongs to build_txt2img_workflow()/
        build_img2img_workflow(), never to ComfyUIEngine's generic
        contract.

        checkpoint_name defaults to build_txt2img_workflow()'s own
        default but is exposed here (Mission 013) because a real
        integration demonstrated the need: a given ComfyUI installation
        is not guaranteed to have a checkpoint under that exact default
        name (confirmed empirically — see Mission 012's post-release
        smoke test). This stays an additive, backward-compatible
        parameter; it does not turn checkpoint_name into a property of
        ComfyUIEngine's generic contract (submit/wait_for_result/
        download_output remain untouched and still know nothing about
        checkpoints).

        reference_image (Mission 023) is None by default — omitting it
        (or passing None explicitly) reproduces the exact txt2img path
        that existed before this mission, byte-for-byte. When provided,
        it must be the exact dict upload_image() returned for the
        reference to use — this method passes it straight into
        build_img2img_workflow() without inspecting it; only that
        function's _load_image_input() knows how to turn it into a
        LoadImage node input.

        denoise (Mission 024) is only meaningful when reference_image is
        provided — it is simply unused on the txt2img path, ignored
        rather than validated. Defaults to build_img2img_workflow()'s
        own DEFAULT_IMG2IMG_DENOISE, so a caller that never overrides it
        reproduces Mission 023's behavior byte-for-byte. This is the one
        point where a caller-facing "reference strength" concept is
        named denoise — GenerationManager forwards it under this exact
        keyword without knowing anything about ComfyUI's graph format.

        lora_name/lora_strength (Mission 059) are forwarded unexamined
        to whichever builder runs below — entirely independent of
        reference_image/denoise, applied identically on both the
        txt2img and img2img paths. lora_name="" (default) reproduces
        this method's pre-Mission-059 output byte-for-byte on both
        paths; see build_txt2img_workflow()/build_img2img_workflow()'s
        own _apply_lora() for the graph-level detail.

        width/height/steps/cfg/sampler_name/scheduler/seed/
        negative_prompt (Mission 096) are forwarded unexamined to
        whichever builder runs below, same DEFAULT_* compatibility
        guarantee as every other parameter here — a caller that never
        overrides them reproduces this method's pre-Mission-096 output
        byte-for-byte (seed excepted, which was already non-deterministic
        by design). width/height are deliberately never passed to
        build_img2img_workflow() — that function has no such parameters
        (ComfyUI derives the latent's dimensions from the loaded
        reference image itself, see its own docstring); passing them on
        the img2img path would silently have no effect, so this method
        does not pretend otherwise by accepting-and-discarding them
        there — see MISSION_096.md section 3/10.

        size_plan (Mission 187) only matters with a reference_image.
        None, or a plan in "reference" mode, leaves the graph exactly as
        it was: the VAE encoder crops the reference around the centre to
        a multiple of 8 by itself. A plan in "custom" mode adds a native
        ImageScale node before the VAE encoding (see
        build_img2img_workflow()) so the output has that exact size. It
        is not an alias for width/height, which stay txt2img-only.
        """
        if reference_image is None:
            workflow = build_txt2img_workflow(
                prompt_text,
                checkpoint_name=checkpoint_name,
                lora_name=lora_name,
                lora_strength=lora_strength,
                width=width,
                height=height,
                steps=steps,
                cfg=cfg,
                sampler_name=sampler_name,
                scheduler=scheduler,
                seed=seed,
                negative_prompt=negative_prompt,
            )
        else:
            resize_kwargs = {}
            if size_plan is not None and size_plan.size_mode == SIZE_MODE_CUSTOM:
                resize_kwargs = {
                    "resize_width": size_plan.output_width,
                    "resize_height": size_plan.output_height,
                    "resize_aspect": size_plan.aspect_mode,
                }

            workflow = build_img2img_workflow(
                prompt_text,
                reference_image,
                checkpoint_name=checkpoint_name,
                denoise=denoise,
                lora_name=lora_name,
                lora_strength=lora_strength,
                steps=steps,
                cfg=cfg,
                sampler_name=sampler_name,
                scheduler=scheduler,
                seed=seed,
                negative_prompt=negative_prompt,
                **resize_kwargs,
            )

        return self._submit_and_download(workflow, output_directory)

    def _submit_and_download(self, workflow: dict, output_directory: str) -> str:
        """
        Shared submit -> wait -> download sequence, extracted in
        Mission 023 so both the txt2img and img2img paths of
        generate_image() run through the exact same transport/error
        handling without duplicating it. Knows nothing about a
        workflow's content (node IDs, class_type) beyond treating it as
        the opaque dict submit() already expects — the choice of which
        graph to build stays entirely in generate_image().
        """
        client_id = str(uuid.uuid4())

        prompt_id = self.submit(workflow, client_id)
        outputs = self.wait_for_result(prompt_id)

        image_reference = self._first_image_reference(outputs)
        if image_reference is None:
            raise ComfyUIEngineError(f"ComfyUI result for prompt {prompt_id} contains no image output")

        return self.download_output(
            image_reference["filename"],
            image_reference.get("subfolder", ""),
            image_reference.get("type", "output"),
            output_directory,
        )

    @staticmethod
    def _first_image_reference(outputs: dict) -> Optional[dict]:
        """
        Returns the first structurally exploitable image reference
        found across all node outputs (any node, regardless of which
        one produced it — generic across workflows/providers), or None
        if outputs contains no node with a non-empty "images" list
        whose first entry carries a usable (non-empty str) "filename".
        A reference missing "filename" is not exploitable — download
        cannot proceed without it — so it is skipped rather than
        returned.
        """
        for node_output in outputs.values():
            images = node_output.get("images")
            if images and isinstance(images[0], dict) and images[0].get("filename"):
                return images[0]
        return None

    @staticmethod
    def _is_timeout(error: BaseException) -> bool:
        # urllib raises the timeout itself while waiting for or reading the
        # response (TimeoutError, alias of socket.timeout) but wraps it in a
        # URLError when it expires while connecting or sending. Decided by
        # type only: no recursion into nested reasons and no inspection of
        # any message text, so a URLError whose `reason` is merely the
        # string "timed out" is not a timeout here.
        if isinstance(error, TimeoutError):
            return True
        return isinstance(error, urllib.error.URLError) and isinstance(error.reason, TimeoutError)

    @staticmethod
    def _timeout_message(seconds: float, target: str) -> str:
        # A timeout only shows that no answer arrived in time: it does not
        # show that the server is unreachable, nor that the work it was
        # asked to do has stopped on its side.
        return (
            f"ComfyUI did not respond within {seconds:g} s for {target} "
            "(request timed out). The Toolkit abandoned this request; "
            "whether ComfyUI is still processing it is unknown."
        )

    def _request_json(self, request: urllib.request.Request, timeout: Optional[float] = None) -> dict:
        # Mission 096: timeout=None (default) keeps every pre-existing
        # caller (list_checkpoints/list_loras/submit/wait_for_result/...)
        # using self._timeout unchanged — only list_samplers()/
        # list_schedulers() below ever pass an explicit override, so a
        # caller wanting a short discovery-specific timeout is never
        # stuck with this instance's own generation-appropriate timeout
        # (120.0s by default — see __init__).
        effective_timeout = timeout if timeout is not None else self._timeout
        try:
            with urllib.request.urlopen(request, timeout=effective_timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            # Mission 151: an HTTPError's body must never reach the
            # json.loads()-then-return path below — that path is for a
            # genuine 2xx response only. Before this mission, a
            # JSON-parseable error body was silently returned here as
            # if it were a normal successful response, discarding
            # error.code entirely (see _comfyui_http_error_detail() for
            # the one narrow, best-effort exception: a known text field
            # already confirmed present in ComfyUI's own /prompt error
            # body is still surfaced, never the body itself).
            detail = self._comfyui_http_error_detail(error)
            message = f"ComfyUI request failed with HTTP {error.code} {error.reason}".rstrip()
            if detail:
                message = f"{message}: {detail}"
            raise ComfyUIEngineError(message) from error
        except (urllib.error.URLError, OSError) as error:
            if self._is_timeout(error):
                raise ComfyUIEngineError(
                    self._timeout_message(effective_timeout, request.selector)
                ) from error
            raise ComfyUIEngineError(f"ComfyUI server unreachable at {self._base_url}: {error}") from error

        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            raise ComfyUIEngineError(f"ComfyUI returned an invalid response: {raw!r}") from error

    @staticmethod
    def _comfyui_http_error_detail(error: urllib.error.HTTPError) -> Optional[str]:
        """
        Mission 151: best-effort extraction of a short, known-safe text
        detail from an HTTPError's body — never the body itself, and
        never a serialization of it (no str(data) fallback). Reads the
        body at most once. Returns None whenever the body is missing,
        not valid JSON, not a dict, or does not carry either of the two
        specific fields below — the caller then falls back to the bare
        HTTP code/reason, exactly as if this method did not exist.

        Priority 1: {"error": {"message": "<text>"}} — ComfyUI's own
        confirmed POST /prompt validation-failure body (verified against
        the official comfyanonymous/ComfyUI source: execution.py's
        validate_prompt() and server.py's POST /prompt route, which
        returns web.json_response({"error": valid[1], "node_errors":
        valid[3]}, status=400) with error shaped as {"type", "message",
        "details", "extra_info"}). node_errors/extra_info/details/the
        full error dict are deliberately never read here.

        Priority 2: a top-level {"message": "<text>"} — a generic
        fallback with no confirmed ComfyUI endpoint using it today, kept
        only because it is exactly as safe (a single known string field,
        nothing else read) and costs nothing when absent.

        No recursive search, no other structure considered.
        """
        try:
            raw = error.read()
        except OSError:
            return None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None

        if not isinstance(data, dict):
            return None

        error_field = data.get("error")
        if isinstance(error_field, dict):
            message = error_field.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()

        message = data.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()

        return None
