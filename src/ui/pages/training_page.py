from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QLineEdit,
    QSpinBox,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QPlainTextEdit,
    QToolButton,
    QScrollArea,
)

from src.engines.onetrainer_config import OneTrainerConfigError
from src.engines.caption_length_check import (
    STATUS_OK,
    STATUS_TOO_LONG,
    STATUS_UNVERIFIABLE,
    fingerprint_caption_inputs,
)
from src.engines.onetrainer_launch import OneTrainerLaunchError, resolve_onetrainer_launch
from src.managers.lora_assessment import ASSESSMENT_NONE, CHECK_MISSING, check_assessment, normalise_status
from src.managers.lora_library_manager import LoRALibraryError
from src.managers.training_manager import (
    TRAINING_ARCHITECTURE_SD15,
    TRAINING_ARCHITECTURE_SDXL,
    TRAINING_ARCHITECTURE_FLUX,
    TRAINING_ARCHITECTURES,
    TRAINING_JOB_ACTIVE_STATES,
    TRAINING_JOB_STATE_RUNNING,
    TRAINING_JOB_STATE_SUCCEEDED,
    TrainingActiveError,
    TrainingJobError,
    TrainingPreparationError,
)
from src.managers.workspace_manager import WorkspaceManagerError
from src.ui.caption_check_worker import CaptionCheckWorker
from src.ui.dialogs.caption_check_dialog import CaptionCheckDialog
from src.ui.dialogs.lora_assessment_dialog import LoraAssessmentDialog
from src.ui.lora_assessment_text import describe_appraisal
from src.ui.training_job_runner import TrainingJobRunner
from src.utils.lora_library_path import LoRALibraryPathError, resolve_lora_library_root

# Mission 097 section 3.7: architecture-appropriate resolution
# suggestions — confirmed against OneTrainer's own real shipped LoRA
# presets ("#sd 1.5 LoRA.json"/"#sdxl 1.0 LoRA.json"/"#flux LoRA.json"),
# applied to resolution_spinbox the moment an architecture is chosen
# (never stored as a Training default — see Training.resolution's own
# docstring). A value the architect then changes manually is never
# overwritten again by this same suggestion.
_SUGGESTED_RESOLUTION_BY_ARCHITECTURE = {
    TRAINING_ARCHITECTURE_SD15: 512,
    TRAINING_ARCHITECTURE_SDXL: 1024,
    TRAINING_ARCHITECTURE_FLUX: 768,
}

# Mission 131: replaces the single shared _DTYPE_UI_CHOICES that used
# to feed every dtype combo alike (Mission 121/126 precedent above,
# kept here only as historical rationale for why a UI-restricted
# vocabulary exists at all). MISSION_130.md's per-role translator
# whitelists proved that "shared list" wrong: train_dtype's real
# vocabulary is not weight_dtype's, and UNet's is not Transformer's.
# Each tuple below is the UI-safe subset for exactly one role, per
# MISSION_131.md section 3 — never imported from onetrainer_config.py's
# own private per-role constants (a Presentation module must not couple
# to a translator module's implementation details), each one's exact
# correspondence (or intentional divergence, Transformer below) to its
# translator whitelist is instead proven by a dedicated contract test.
#
# Train dtype UI == _TRAIN_DTYPE_VALUES (translator) exactly, 4 values.
# NFLOAT_4 is deliberately absent — never a valid train_dtype for
# OneTrainer (MISSION_130.md section 6), only ever a weight_dtype.
_TRAIN_DTYPE_UI_CHOICES = ("FLOAT_32", "FLOAT_16", "BFLOAT_16", "TFLOAT_32")

# Text Encoder / Text Encoder 2 / VAE weight dtype UI ==
# _TE_TE2_VAE_WEIGHT_DTYPE_VALUES (translator) exactly, 5 values.
# TFLOAT_32 is deliberately absent — never a valid weight_dtype for any
# component (MISSION_130.md section 7), only ever a train_dtype.
_TE_WEIGHT_DTYPE_UI_CHOICES = ("FLOAT_32", "BFLOAT_16", "FLOAT_16", "FLOAT_8", "NFLOAT_4")

# UNet weight dtype UI == _UNET_WEIGHT_DTYPE_VALUES (translator)
# exactly, 7 values: the TE/TE2/VAE base 5 plus FLOAT_W8A8/INT_W8A8.
# Both are self-contained in OneTrainer (no companion checkpoint format
# required) and their only real constraint — the weight gradient is
# unsupported for full finetuning (modules/module/quantized/
# LinearW8A8.py) — is already structurally satisfied here, since
# training_method stays hardcoded "LORA" in the translator
# (MISSION_131.md section 5).
_UNET_WEIGHT_DTYPE_UI_CHOICES = (
    "FLOAT_32", "BFLOAT_16", "FLOAT_16", "FLOAT_8", "NFLOAT_4", "FLOAT_W8A8", "INT_W8A8",
)

# Transformer weight dtype UI — a deliberate 7-value SUBSET of
# _TRANSFORMER_WEIGHT_DTYPE_VALUES (translator, 10 values), never an
# equality contract (MISSION_131.md sections 3/4/13/21). The 3 excluded
# translator-valid values — GGUF/GGUF_A8_FLOAT/GGUF_A8_INT — require
# the transformer to be loaded from an actual .gguf file
# (diffusers.GGUFQuantizationConfig via FluxModelLoader.py's
# from_single_file()), a companion model-source override this Toolkit
# does not model (only base_model_name exists). Exposing them here
# without that companion field would recreate exactly the failure this
# mission eliminates: an apparently valid UI choice producing an
# incomplete runtime configuration. The translator itself keeps
# accepting all 10 values unchanged — only the UI narrows to the 7
# below, currently identical in content to _UNET_WEIGHT_DTYPE_UI_CHOICES
# above (both are "the safe autonomous subset") but declared as an
# independent contract on purpose: nothing here derives one list from
# the other, so a future change to either role's UI vocabulary can
# never silently affect the other. If the two ever diverge,
# main_model_weight_dtype_combo (see _apply_architecture_to_dtype_
# fields() below) will need to actually repopulate its items per role
# instead of being built once from the UNet list, as it is today.
_TRANSFORMER_WEIGHT_DTYPE_UI_CHOICES = (
    "FLOAT_32", "BFLOAT_16", "FLOAT_16", "FLOAT_8", "NFLOAT_4", "FLOAT_W8A8", "INT_W8A8",
)

# Mission 132: full exposure of TimestepDistribution's 7 real OneTrainer
# enum values (strict equality with _TIMESTEP_DISTRIBUTION_VALUES in
# src/engines/onetrainer_config.py, hardened by Mission 130) — Mission
# 126 originally restricted this to UNIFORM/LOGIT_NORMAL only, leaving
# 5 translator-valid values unreachable from this UI.
_TIMESTEP_DISTRIBUTION_UI_CHOICES = (
    "UNIFORM",
    "SIGMOID",
    "LOGIT_NORMAL",
    "HEAVY_TAIL",
    "COS_MAP",
    "INVERTED_PARABOLA",
    "BETA",
)


def _build_dtype_combo(choices) -> QComboBox:
    combo = QComboBox()
    combo.addItem("(non configuré)", "")
    for value in choices:
        combo.addItem(value, value)
    return combo


# Mission 127 section 6: the 3 real values of OneTrainer's own
# GradientCheckpointingMethod enum, transmitted verbatim — never a
# Toolkit-facing translation (unlike lora_layer_filter's "ATTN_MLP").
# Generic to every architecture this project supports (see
# MISSION_127.md section 3.1) — never filtered by architecture, unlike
# the Flow-matching (FLUX) section of Mission 126.
_GRADIENT_CHECKPOINTING_UI_CHOICES = ("OFF", "ON", "CPU_OFFLOADED")


# Mission 127 section 7: the tooltip is a mandatory, factual contract
# term of this mission — CPU_OFFLOADED must never be presented as a
# universal VRAM improvement over ON. The real asymmetry (confirmed by
# direct reading of OneTrainer's own LayerOffloadConductor/checkpointing
# code, MISSION_127.md section 3.2/5): on SD1.5/SDXL, with OneTrainer's
# own default offloading settings (enable_activation_offloading=True,
# enable_async_offloading=True, layer_offload_fraction=0.0 — none of
# which this mission exposes), CPU_OFFLOADED behaves exactly like ON,
# because the UNet never gets an offloading conductor attached
# (offload_enabled=False, hardcoded in OneTrainer's own setup code) and
# its Text Encoder has no offloadable activation parameters registered.
# Only FLUX gets a real, additional benefit from CPU_OFFLOADED alone —
# activation offloading of its transformer blocks.
_GRADIENT_CHECKPOINTING_TOOLTIP = (
    "OFF : pas de gradient checkpointing (activations conservées telles quelles).\n"
    "ON : gradient checkpointing standard (recalcule les activations au lieu de "
    "les conserver — réduit la VRAM, augmente le temps d'entraînement).\n"
    "CPU_OFFLOADED : ajoute un déplacement des activations vers la RAM système, "
    "là où l'architecture OneTrainer le supporte. Avec les réglages d'offloading "
    "actuels du moteur, cela apporte un déplacement d'activations réel pour FLUX ; "
    "pour SD1.5/SDXL, le comportement reste identique à ON tant que le layer "
    "offloading n'est pas configuré séparément (non exposé par ce Toolkit)."
)


def _build_gradient_checkpointing_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("(non configuré)", "")
    for value in _GRADIENT_CHECKPOINTING_UI_CHOICES:
        combo.addItem(value, value)
    combo.setToolTip(_GRADIENT_CHECKPOINTING_TOOLTIP)
    return combo


# Mission 122 section 3.5: the UI-proposed vocabulary is deliberately
# narrower than the 43 real Optimizer values OneTrainer accepts —
# restricted to the 3 values backed directly by torch.optim, with no
# third-party optimizer dependency (bitsandbytes/prodigyopt/lion_pytorch/
# dadaptation/adv_optm/schedulefree/muon/pytorch_optimizer/timm — all
# confirmed installed in the real venv but never required by these three)
# and no 8-bit/quantized variant. Never presented as OneTrainer's
# complete optimizer vocabulary — the Domain (OneTrainerOptimizerSettings.
# optimizer: str) stays capable of storing any of the 43 real values
# (e.g. from a hand-edited project.json), same defensive tolerance as
# the dtype/learning_rate_scheduler vocabularies above.
_OPTIMIZER_UI_CHOICES = ("ADAM", "ADAMW", "SGD")


def _build_optimizer_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("(non configuré)", "")
    for value in _OPTIMIZER_UI_CHOICES:
        combo.addItem(value, value)
    return combo


# Mission 124: tri-state combo for text_encoder_train/text_encoder_2_train
# — a checkbox cannot represent "not configured" as a third state
# distinct from both True and False, hence a combo (same reasoning as
# every other "(non configuré)"-first combo on this page). "Entraîné"/
# "Gelé" match this page's existing French labeling conventions.
def _build_text_encoder_train_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Non configuré", None)
    combo.addItem("Entraîné", True)
    combo.addItem("Gelé", False)
    return combo


# Mission 128 section 5/12: UI-only sentinel for the "Arrêter après" mode
# choice — never one of OneTrainerSettings' own real
# text_encoder_stop_training_mode values ("NEVER"/"EPOCH"/"STEP"). The
# real mode actually sent to TrainingManager.update() when this sentinel
# is selected comes from the paired unit combo below (EPOCH or STEP),
# never this sentinel itself (see save_training_parameters()).
_STOP_TRAINING_STOP_AFTER = "STOP_AFTER"

# Mission 128 section 4/12: three user-facing states — TimeUnit.ALWAYS
# and the SECOND/MINUTE/HOUR units are deliberately never offered here
# (no Toolkit product need identified for ALWAYS; SECOND/MINUTE/HOUR are
# themselves excluded by OneTrainer's own official UI for this exact
# field via supports_time_units=False — see MISSION_128.md section 3/4/5).
def _build_stop_training_mode_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Non configuré", "")
    combo.addItem("Toujours entraîner", "NEVER")
    combo.addItem("Arrêter après", _STOP_TRAINING_STOP_AFTER)
    return combo


# Mission 128 section 5/12: only the two real OneTrainer TimeUnit values
# this mission exposes as a numeric "stop after" unit — never STEP/EPOCH
# shown as raw engine strings to the user.
def _build_stop_training_unit_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Epochs", "EPOCH")
    combo.addItem("Steps", "STEP")
    return combo


# Mission 128 section 14: factual tooltip for the Steps unit choice —
# never promises an exact number of optimizer updates. The micro-audit
# traced train_progress.global_step to be incremented per micro-batch
# (GenericTrainer.py), while the stop condition is only ever evaluated
# on a real optimizer step (__is_update_step()) — with gradient
# accumulation greater than 1, "Steps" therefore does not directly
# equal the number of real weight updates.
_STOP_TRAINING_STEP_TOOLTIP = (
    "Steps follows OneTrainer's own training-step counter. With gradient "
    "accumulation greater than 1, this does not necessarily equal the "
    "number of optimizer updates."
)


# Mission 126 section 2.5/8: "(non configuré)" first, same convention
# as every other dtype-style combo on this page — carries only
# _TIMESTEP_DISTRIBUTION_UI_CHOICES' restricted vocabulary, never a raw
# OneTrainer string beyond it.
def _build_timestep_distribution_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("(non configuré)", "")
    for value in _TIMESTEP_DISTRIBUTION_UI_CHOICES:
        combo.addItem(value, value)
    return combo


# Mission 126 section 2.6: same tri-state combo pattern as
# _build_text_encoder_train_combo() above, reused verbatim — "Activé"/
# "Désactivé" match this page's existing French labeling conventions
# for a boolean tri-state (distinct from "Entraîné"/"Gelé", which is
# specific to the Text Encoder train semantics).
def _build_dynamic_timestep_shifting_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Non configuré", None)
    combo.addItem("Activé", True)
    combo.addItem("Désactivé", False)
    return combo


# Mission 124 section 2.E/4.4: no OneTrainer-internal string ("attentions",
# "attn,ff.net") is ever exposed here — this combo carries only Toolkit's
# own functional discriminant ("ATTN_MLP"), translated to the real
# OneTrainer layer_filter/layer_filter_regex pair exclusively in
# src/engines/onetrainer_config.py.
def _build_lora_layer_filter_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Non configuré", "")
    combo.addItem("Attention + MLP uniquement", "ATTN_MLP")
    return combo


class TrainingPage(QWidget):

    # Mission 109: local Presentation-layer signal, mirror of
    # PromptsPage.send_to_inference_requested (Mission 033) — carries
    # only the lora_id of a Job's already-imported LoRA, never a Domain
    # mutation. MainWindow is the sole subscriber/mediator; TrainingPage
    # never references InferencePage directly.
    use_lora_in_inference_requested = Signal(str)

    def __init__(
        self,
        training_manager,
        dataset_manager,
        workspace_manager,
        application_settings_manager,
        lora_library_manager,
    ):
        super().__init__()

        self.training_manager = training_manager
        self.dataset_manager = dataset_manager
        # Mission 036: source of authority for "no Workspace open" vs
        # "Workspace open without a principal Character" — see
        # create_training() below. Note: the "Aucun dataset disponible"
        # branch above it (list_datasets() empty) is a distinct,
        # out-of-scope ambiguity — see Mission 036 specification.
        self.workspace_manager = workspace_manager
        # Mission 100: the sole source of ApplicationSettings.onetrainer_path
        # — never ApplicationSettings.python_path (see
        # src/engines/onetrainer_launch.py's own docstring for why).
        self.application_settings_manager = application_settings_manager
        # Mission 103: same Central LoRA Library the Bibliothèque tab and
        # InferencePage already share — reused as-is, no new storage.
        self.lora_library_manager = lora_library_manager

        # Caption length check: runtime-only, never persisted. At most one
        # analysis in flight; the last report is kept only to describe it in
        # the label below, and is shown as current only while its session and
        # analyzed texts are unchanged (see _caption_report_is_current()).
        self._caption_check_worker = None
        self._caption_check_serial = 0
        self._caption_check_expected = None
        self._last_caption_check = None
        self._caption_check_note = ""

        # Mission 100: runtime-only, never persisted — the runner/job
        # this Page is currently watching, at most one at a time (same
        # "single active operation" shape as GenerationManager._busy).
        # None whenever no Job started from this Page is in flight.
        self._active_runner = None
        self._active_job_id = None
        self._cancel_in_flight = False

        # Mission 161: runtime-only, never persisted, distinct from the
        # 3 attributes above — the job_id of a Job whose real process
        # TrainingJobRunner has already conclusively finished (state/
        # final_output_path/error_message all already known), but whose
        # terminal state could not be persisted (WorkspaceManagerError
        # during _on_job_finished()) even after the user was offered an
        # explicit retry. The Job stays genuinely `starting`/`running`
        # in the Domain (never forced terminal — TrainingManager.
        # has_active_job() keeps returning True) — this is exclusively
        # a Page-level exemption consulted by is_training_active(), so
        # this one specific, already-resolved-in-reality Job no longer
        # blocks New/Open/Rename/Close. At most one at a time: while
        # set, start_training() itself refuses a new Job (see its own
        # guard) so this can never be silently overwritten by a second,
        # different deferred Job before the first is resolved.
        self._deferred_job_id = None

        # Mission 105: dirty-draft protection for the 8 persistent
        # parameters below, same canonical pattern as CharactersPage/
        # LoRAPage/SettingsPage (Mission 078)/PromptsPage (Mission 038) —
        # a single flag for the whole form, never one per field.
        # _loaded_training_id distinguishes a non-destructive refresh
        # (active_training_id unchanged) from a genuine context change,
        # exactly like _loaded_lora_id/_loaded_prompt_id elsewhere.
        self._dirty = False
        self._loaded_training_id = None

        # Rename editor: identity (id) and value that name_edit was last loaded for, plus a reentrancy guard for the
        # commit-on-blur call. A draft is derived from these by direct comparison; strictly independent of every other
        # draft state of this page.
        self._name_editor_owner_id = None
        self._name_editor_loaded_value = ""
        self._renaming_in_progress = False

        # Post-M121 correctif (hors périmètre M121 lui-même) : l'ajout de
        # la section "Advanced settings" a fait dépasser la hauteur totale
        # de TrainingPage au-delà d'une fenêtre normale, rendant le bas de
        # la page (dont la zone "Résultats des entraînements") physiquement
        # inatteignable — même symptôme et même solution que le mini-
        # correctif déjà appliqué à SettingsPage (hors périmètre Mission
        # 115) : le contenu existant, inchangé, est construit dans
        # content_widget puis placé dans un QScrollArea. `layout` référence
        # toujours exactement le même QVBoxLayout que tout le code
        # ci-dessous continue de peupler sans aucun changement.
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.NoFrame)
        outer_layout.addWidget(scroll_area)

        content_widget = QWidget()
        scroll_area.setWidget(content_widget)

        layout = QVBoxLayout(content_widget)

        title = QLabel("Training")
        title.setStyleSheet("font-size:24px;font-weight:bold;")
        layout.addWidget(title)

        training_buttons = QHBoxLayout()

        self.new_button = QPushButton("Nouvelle session")
        self.new_button.clicked.connect(self.create_training)

        self.delete_button = QPushButton("Supprimer")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_training)

        training_buttons.addWidget(self.new_button)
        training_buttons.addWidget(self.delete_button)

        layout.addLayout(training_buttons)

        self.training_list = QListWidget()
        self.training_list.currentItemChanged.connect(self.on_training_selection_changed)

        layout.addWidget(self.training_list)

        # Mission 054: renaming is an immediate-commit edit, independent
        # of the Mission 051 alphabetical sort and of dataset_label
        # below — mirrors PromptsPage.name_edit.
        self.name_edit = QLineEdit()
        self.name_edit.editingFinished.connect(self.rename_training)

        layout.addWidget(self.name_edit)

        self.dataset_label = QLabel("")

        layout.addWidget(self.dataset_label)

        # Mission 097: generic training hyperparameters — an explicit
        # "Enregistrer" commit, same pattern as LoRAPage.save_metadata()
        # (Mission 073's combined multi-field TrainingManager.update()),
        # never an immediate per-field commit like name_edit above.
        #
        # Mission 097 crash investigation (docs/missions/MISSION_097.md):
        # regrouped into a single QFormLayout (established pattern — see
        # LoRAPage.metadata_form) instead of one QHBoxLayout per field.
        # This is a structural simplification (same fields, same
        # behavior, fewer QLayout container objects) — it does not by
        # itself fix the native crash investigated in that mission; the
        # actual fix was to the test-only Qt dialog safety net.
        base_model_field = QHBoxLayout()

        self.base_model_edit = QLineEdit()
        self.base_model_edit.textChanged.connect(self._on_training_parameters_changed)
        self.base_model_browse_button = QPushButton("Parcourir un fichier…")
        self.base_model_browse_button.clicked.connect(self.browse_base_model_source)

        base_model_field.addWidget(self.base_model_edit)
        base_model_field.addWidget(self.base_model_browse_button)

        self.architecture_combo = QComboBox()
        self.architecture_combo.addItems(TRAINING_ARCHITECTURES)
        self.architecture_combo.setCurrentIndex(-1)
        # Mission 105: on_architecture_changed() itself now also marks
        # the form dirty (see its own body below) — a single connection,
        # never a second one to the same signal.
        self.architecture_combo.currentTextChanged.connect(self.on_architecture_changed)

        self.resolution_spinbox = QSpinBox()
        self.resolution_spinbox.setRange(64, 4096)
        self.resolution_spinbox.setSingleStep(64)
        self.resolution_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.epochs_spinbox = QSpinBox()
        self.epochs_spinbox.setRange(1, 10000)
        self.epochs_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.learning_rate_spinbox = QDoubleSpinBox()
        self.learning_rate_spinbox.setRange(0.0, 1.0)
        self.learning_rate_spinbox.setDecimals(6)
        self.learning_rate_spinbox.setSingleStep(0.0001)
        self.learning_rate_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.lora_rank_spinbox = QSpinBox()
        self.lora_rank_spinbox.setRange(1, 256)
        self.lora_rank_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.lora_alpha_spinbox = QDoubleSpinBox()
        self.lora_alpha_spinbox.setRange(0.0, 256.0)
        self.lora_alpha_spinbox.setDecimals(2)
        self.lora_alpha_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.trigger_word_edit = QLineEdit()
        self.trigger_word_edit.textChanged.connect(self._on_training_parameters_changed)

        # Mission 120: 0 displayed literally means "not configured" —
        # unlike resolution_spinbox above, there is no architecture-
        # suggested value to fall back to, so 0 stays a real, visible
        # choice in the spinbox itself (its range starts at 0, not 1).
        # Leaving it at 0 omits the key entirely from the built
        # OneTrainer config (see build_training_config()), exactly
        # reproducing today's behavior.
        self.batch_size_spinbox = QSpinBox()
        self.batch_size_spinbox.setRange(0, 4096)
        self.batch_size_spinbox.setSpecialValueText("(non configuré)")
        self.batch_size_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        self.gradient_accumulation_steps_spinbox = QSpinBox()
        self.gradient_accumulation_steps_spinbox.setRange(0, 4096)
        self.gradient_accumulation_steps_spinbox.setSpecialValueText("(non configuré)")
        self.gradient_accumulation_steps_spinbox.valueChanged.connect(
            self._on_training_parameters_changed
        )

        # Mission 120 section 4: vocabulary deliberately restricted to
        # OneTrainer's own LearningRateScheduler values this mission
        # actually supports — CUSTOM excluded (would need
        # custom_learning_rate_scheduler/scheduler_params, out of
        # scope). Empty string (blank first entry) means "not
        # configured" — never one of these real enum values.
        self.learning_rate_scheduler_combo = QComboBox()
        self.learning_rate_scheduler_combo.addItem("(non configuré)", "")
        self.learning_rate_scheduler_combo.addItem("Constant", "CONSTANT")
        self.learning_rate_scheduler_combo.addItem("Linear", "LINEAR")
        self.learning_rate_scheduler_combo.addItem("Cosine", "COSINE")
        self.learning_rate_scheduler_combo.addItem(
            "Cosine with restarts", "COSINE_WITH_RESTARTS"
        )
        self.learning_rate_scheduler_combo.addItem(
            "Cosine with hard restarts", "COSINE_WITH_HARD_RESTARTS"
        )
        self.learning_rate_scheduler_combo.addItem("REX", "REX")
        self.learning_rate_scheduler_combo.addItem("Adafactor", "ADAFACTOR")
        self.learning_rate_scheduler_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        # Mission 121: precision/weight-dtype fields — see
        # src/domain/onetrainer_settings.py's own docstring and
        # MISSION_121.md section 3 for the full architectural contract.
        # unet_weight_dtype/transformer_weight_dtype stay two distinct
        # Domain fields (never fused) even though only one combo is
        # ever shown at a time — _main_model_dtype_field tracks which
        # one main_model_weight_dtype_combo currently represents, and
        # each draft is explicitly reset to "" the moment it becomes
        # incompatible with the selected architecture (see
        # on_architecture_changed() below) — never silently carried
        # over nor resurfacing later in the same editing session.
        self._unet_weight_dtype_draft = ""
        self._transformer_weight_dtype_draft = ""
        self._main_model_dtype_field = "unet_weight_dtype"

        # Mission 131 section 7/9/10: generalizes the draft pattern
        # above to the four dtype fields that were, until now, written
        # straight from their combo's currentData() on every Save — the
        # latent silent-loss bug MISSION_131.md section 8 documents.
        # Each draft always holds the real Domain value, even the
        # moment it is not representable in its combo (a legacy invalid
        # value, or an advanced translator-valid value this UI does not
        # expose) — see _load_training_parameters()/
        # save_training_parameters() below. Unlike unet/transformer
        # above, these four are never reset by an architecture switch —
        # that reset is a narrower, pre-existing Mission 129 contract
        # specific to the UNet/Transformer role swap, deliberately not
        # reopened here (MISSION_131.md section 15).
        self._train_dtype_draft = ""
        self._text_encoder_weight_dtype_draft = ""
        self._text_encoder_2_weight_dtype_draft = ""
        self._vae_weight_dtype_draft = ""

        # Mission 132 section 5: same generalization, applied to
        # timestep_distribution — even now that the UI exposes all 7
        # translator-valid values (see _TIMESTEP_DISTRIBUTION_UI_CHOICES
        # above), the Domain field remains a permissive str, capable of
        # carrying a legacy/invalid/future value this combo cannot
        # represent. Deliberately not added to the reset list of
        # _apply_architecture_to_dtype_fields() below — that reset stays
        # scoped to the unet/transformer pair only (Mission 129).
        self._timestep_distribution_draft = ""

        self.train_dtype_combo = _build_dtype_combo(_TRAIN_DTYPE_UI_CHOICES)
        self.train_dtype_combo.currentIndexChanged.connect(self._on_train_dtype_changed)

        # Mission 127: generic to every architecture — never reset or
        # hidden on architecture change (unlike the FLUX-only Flow-
        # matching combos of Mission 126), see on_architecture_changed()
        # below (this widget is deliberately absent from its reset/
        # visibility loop).
        self.gradient_checkpointing_combo = _build_gradient_checkpointing_combo()
        self.gradient_checkpointing_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        # Mission 131 section 6/13: built once from the UNet list — SD1.5/
        # SDXL (UNet) and FLUX (Transformer) currently share the exact
        # same 7-value safe subset (see _TRANSFORMER_WEIGHT_DTYPE_UI_CHOICES's
        # own docstring above), so no dynamic per-architecture repopulation
        # is introduced: it would add complexity with no observable
        # behavior difference today. _apply_architecture_to_dtype_fields()
        # below only ever swaps the label and the active draft, never the
        # combo's items — if the two role lists ever diverge, that method
        # is where a real items-repopulation (blockSignals-guarded) would
        # need to be added.
        self.main_model_weight_dtype_combo = _build_dtype_combo(_UNET_WEIGHT_DTYPE_UI_CHOICES)
        self.main_model_weight_dtype_combo.currentIndexChanged.connect(
            self._on_main_model_weight_dtype_changed
        )

        self.text_encoder_weight_dtype_combo = _build_dtype_combo(_TE_WEIGHT_DTYPE_UI_CHOICES)
        self.text_encoder_weight_dtype_combo.currentIndexChanged.connect(
            self._on_text_encoder_weight_dtype_changed
        )

        self.text_encoder_2_weight_dtype_combo = _build_dtype_combo(_TE_WEIGHT_DTYPE_UI_CHOICES)
        self.text_encoder_2_weight_dtype_combo.currentIndexChanged.connect(
            self._on_text_encoder_2_weight_dtype_changed
        )

        self.vae_weight_dtype_combo = _build_dtype_combo(_TE_WEIGHT_DTYPE_UI_CHOICES)
        self.vae_weight_dtype_combo.currentIndexChanged.connect(
            self._on_vae_weight_dtype_changed
        )

        # Mission 124: whether each Text Encoder actually gets a LoRA
        # adapter/gradients — independent of its weight_dtype above (see
        # src/domain/onetrainer_settings.py's own docstring). TE2's
        # visibility follows exactly the same architecture-driven rule
        # as text_encoder_2_weight_dtype_combo (see
        # _apply_architecture_to_dtype_fields() below), never a second
        # architecture check.
        self.text_encoder_train_combo = _build_text_encoder_train_combo()
        self.text_encoder_train_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        self.text_encoder_2_train_combo = _build_text_encoder_train_combo()
        self.text_encoder_2_train_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        # Mission 128: "Training duration" for each Text Encoder — mode
        # combo (Non configuré / Toujours entraîner / Arrêter après) plus
        # a Value/Unit pair, visible/enabled only in "Arrêter après" (see
        # _apply_stop_training_ui_state() below). TE2's own widgets follow
        # exactly the same architecture-driven visibility rule as
        # text_encoder_2_train_combo above for showing/hiding — but
        # deliberately never the same reset-on-incompatible-architecture
        # behavior (see _apply_architecture_to_dtype_fields() below and
        # MISSION_128.md section 10 for the documented, intentional
        # divergence: this mission's own new fields persist their Domain
        # value across a temporary architecture switch, never reset).
        self.text_encoder_stop_training_mode_combo = _build_stop_training_mode_combo()
        self.text_encoder_stop_training_mode_combo.currentIndexChanged.connect(
            self._on_text_encoder_stop_training_mode_changed
        )
        self.text_encoder_stop_training_value_spinbox = QSpinBox()
        self.text_encoder_stop_training_value_spinbox.setRange(1, 1_000_000)
        self.text_encoder_stop_training_value_spinbox.valueChanged.connect(
            self._on_training_parameters_changed
        )
        self.text_encoder_stop_training_unit_combo = _build_stop_training_unit_combo()
        self.text_encoder_stop_training_unit_combo.setToolTip(_STOP_TRAINING_STEP_TOOLTIP)
        self.text_encoder_stop_training_unit_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        self.text_encoder_2_stop_training_label = QLabel("Text Encoder 2 training duration :")
        self.text_encoder_2_stop_training_mode_combo = _build_stop_training_mode_combo()
        self.text_encoder_2_stop_training_mode_combo.currentIndexChanged.connect(
            self._on_text_encoder_2_stop_training_mode_changed
        )
        self.text_encoder_2_stop_training_value_spinbox = QSpinBox()
        self.text_encoder_2_stop_training_value_spinbox.setRange(1, 1_000_000)
        self.text_encoder_2_stop_training_value_spinbox.valueChanged.connect(
            self._on_training_parameters_changed
        )
        self.text_encoder_2_stop_training_unit_combo = _build_stop_training_unit_combo()
        self.text_encoder_2_stop_training_unit_combo.setToolTip(_STOP_TRAINING_STEP_TOOLTIP)
        self.text_encoder_2_stop_training_unit_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        self._apply_stop_training_ui_state(
            self.text_encoder_stop_training_mode_combo,
            self.text_encoder_stop_training_value_spinbox,
            self.text_encoder_stop_training_unit_combo,
        )
        self._apply_stop_training_ui_state(
            self.text_encoder_2_stop_training_mode_combo,
            self.text_encoder_2_stop_training_value_spinbox,
            self.text_encoder_2_stop_training_unit_combo,
        )

        # Mission 124: which LoRA layers actually receive an adapter —
        # valid for all three architectures, no visibility restriction.
        self.lora_layer_filter_combo = _build_lora_layer_filter_combo()
        self.lora_layer_filter_combo.currentIndexChanged.connect(
            self._on_training_parameters_changed
        )

        # Mission 122: optimizer selection — see
        # src/domain/onetrainer_optimizer_settings.py's own docstring and
        # MISSION_122.md section 3 for the full architectural contract.
        self.optimizer_combo = _build_optimizer_combo()
        self.optimizer_combo.currentIndexChanged.connect(self._on_training_parameters_changed)

        # Mission 126 section 2.5/2.6/2.7: flow-matching timestep/noise
        # settings — FLUX-only (see _apply_architecture_to_dtype_fields()
        # below for the visibility/reset contract, same pattern as
        # Text Encoder 2). timestep_distribution/dynamic_timestep_shifting
        # follow the exact same combo conventions as every other
        # dtype-style/tri-state field on this page.
        self.timestep_distribution_combo = _build_timestep_distribution_combo()
        self.timestep_distribution_combo.currentIndexChanged.connect(
            self._on_timestep_distribution_changed
        )

        self.dynamic_timestep_shifting_combo = _build_dynamic_timestep_shifting_combo()
        self.dynamic_timestep_shifting_combo.currentIndexChanged.connect(
            self._on_dynamic_timestep_shifting_changed
        )

        # Mission 126 section 2.7/7: timestep_shift is Optional[float] —
        # a QDoubleSpinBox alone cannot represent "not configured" as a
        # third state distinct from any real float (unlike the combos
        # above), hence a checkbox pairing instead of a sentinel value.
        # Unchecked -> Domain None; checked -> Domain = the spinbox's
        # current value, including 1.0 explicit (see
        # save_training_parameters() below).
        self.timestep_shift_checkbox = QCheckBox("Configurer le timestep shift")
        self.timestep_shift_checkbox.toggled.connect(self._on_timestep_shift_checkbox_toggled)

        # No OneTrainer-side min/max exists for this field (its own
        # official UI uses a free-text entry with no validation,
        # confirmed by direct inspection of modules/ui/TrainingTab.py —
        # see MISSION_126.md section 1) — this range is a purely
        # technical Qt bound wide enough to never truncate any
        # realistic value, never a Toolkit-imposed business limit.
        self.timestep_shift_spinbox = QDoubleSpinBox()
        self.timestep_shift_spinbox.setRange(-1000.0, 1000.0)
        self.timestep_shift_spinbox.setDecimals(3)
        self.timestep_shift_spinbox.setSingleStep(0.1)
        self.timestep_shift_spinbox.setValue(1.0)
        self.timestep_shift_spinbox.valueChanged.connect(self._on_training_parameters_changed)

        # Mission 126 section 8: initial enabled state — checkbox starts
        # unchecked, so the spinbox must start disabled too.
        self._apply_dynamic_timestep_shifting_ui_state()

        # Mission 125 section 6/7: "Basic settings" groups exactly the
        # fields a user must normally understand/modify to configure an
        # ordinary training run — classified by real usage, never by
        # historical addition order (see MISSION_125.md section 6 for the
        # full audit). Bold label added for visual symmetry with the
        # "Advanced settings" toggle immediately below, making the
        # Basic/Advanced separation explicit rather than implicit.
        basic_settings_label = QLabel("Basic settings")
        basic_settings_label.setStyleSheet("font-weight:bold;")
        layout.addWidget(basic_settings_label)

        training_form = QFormLayout()
        training_form.addRow("Modèle de base :", base_model_field)
        training_form.addRow("Architecture :", self.architecture_combo)
        training_form.addRow("Résolution :", self.resolution_spinbox)
        training_form.addRow("Epochs :", self.epochs_spinbox)
        training_form.addRow("Learning rate :", self.learning_rate_spinbox)
        training_form.addRow("LoRA rank :", self.lora_rank_spinbox)
        training_form.addRow("LoRA alpha :", self.lora_alpha_spinbox)
        training_form.addRow("Trigger word :", self.trigger_word_edit)
        training_form.addRow("Batch size :", self.batch_size_spinbox)

        layout.addLayout(training_form)

        # Mission 121 section 7: a genuinely repliable section — a
        # QToolButton title/toggle plus a QWidget container whose only
        # changed property is `visible`. Deliberately NOT a checkable
        # QGroupBox: Qt's QGroupBox.setCheckable() conventionally means
        # "enable/disable this group's content" (it auto-disables its
        # children when unchecked), which would create a real ambiguity
        # here ("Advanced settings unchecked" could be misread as
        # "ignore the advanced settings") — see MISSION_121.md section 7
        # for the full rationale. Folding/unfolding never touches any
        # value and never marks the form dirty by itself — only
        # `_on_advanced_settings_toggled()` is connected to `toggled`.
        # Local to this Page only, not a generic Accordion abstraction.
        self.advanced_settings_toggle = QToolButton()
        self.advanced_settings_toggle.setText("Advanced settings")
        self.advanced_settings_toggle.setCheckable(True)
        self.advanced_settings_toggle.setArrowType(Qt.RightArrow)
        self.advanced_settings_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.advanced_settings_toggle.toggled.connect(self._on_advanced_settings_toggled)

        layout.addWidget(self.advanced_settings_toggle)

        self.advanced_settings_container = QWidget()
        self.advanced_settings_container.setVisible(False)

        advanced_settings_form = QFormLayout(self.advanced_settings_container)

        # Mission 125 section 6: reclassified from Basic to Advanced —
        # never surfaced by any of OneTrainer's own 3 official LoRA
        # presets (SD1.5/SDXL/FLUX all leave it at "CONSTANT", see
        # MISSION_125.md section 4), a specialized scheduling choice a
        # user does not need to understand for an ordinary training run.
        training_schedule_label = QLabel("Training schedule")
        training_schedule_label.setStyleSheet("font-weight:bold;")
        advanced_settings_form.addRow(training_schedule_label)

        advanced_settings_form.addRow(
            "Learning rate scheduler :", self.learning_rate_scheduler_combo
        )

        precision_memory_label = QLabel("Precision / Memory")
        precision_memory_label.setStyleSheet("font-weight:bold;")
        advanced_settings_form.addRow(precision_memory_label)

        advanced_settings_form.addRow("Training dtype :", self.train_dtype_combo)

        advanced_settings_form.addRow(
            "Gradient checkpointing :", self.gradient_checkpointing_combo
        )

        # Mission 125 section 6: reclassified from Basic to Advanced,
        # grouped here — a memory/technical trade-off (simulating a
        # larger effective batch size) never surfaced by any of the 3
        # official LoRA presets (MISSION_125.md section 4).
        advanced_settings_form.addRow(
            "Gradient accumulation steps :", self.gradient_accumulation_steps_spinbox
        )

        self.main_model_weight_dtype_label = QLabel("UNet weight dtype :")
        advanced_settings_form.addRow(
            self.main_model_weight_dtype_label, self.main_model_weight_dtype_combo
        )

        advanced_settings_form.addRow(
            "Text Encoder weight dtype :", self.text_encoder_weight_dtype_combo
        )
        advanced_settings_form.addRow(
            "Text Encoder train :", self.text_encoder_train_combo
        )

        text_encoder_stop_training_field = QHBoxLayout()
        text_encoder_stop_training_field.addWidget(self.text_encoder_stop_training_mode_combo)
        text_encoder_stop_training_field.addWidget(self.text_encoder_stop_training_value_spinbox)
        text_encoder_stop_training_field.addWidget(self.text_encoder_stop_training_unit_combo)
        advanced_settings_form.addRow(
            "Text Encoder training duration :", text_encoder_stop_training_field
        )

        self.text_encoder_2_weight_dtype_label = QLabel("Text Encoder 2 weight dtype :")
        advanced_settings_form.addRow(
            self.text_encoder_2_weight_dtype_label, self.text_encoder_2_weight_dtype_combo
        )
        self.text_encoder_2_train_label = QLabel("Text Encoder 2 train :")
        advanced_settings_form.addRow(
            self.text_encoder_2_train_label, self.text_encoder_2_train_combo
        )

        text_encoder_2_stop_training_field = QHBoxLayout()
        text_encoder_2_stop_training_field.addWidget(self.text_encoder_2_stop_training_mode_combo)
        text_encoder_2_stop_training_field.addWidget(self.text_encoder_2_stop_training_value_spinbox)
        text_encoder_2_stop_training_field.addWidget(self.text_encoder_2_stop_training_unit_combo)
        advanced_settings_form.addRow(
            self.text_encoder_2_stop_training_label, text_encoder_2_stop_training_field
        )

        advanced_settings_form.addRow("VAE weight dtype :", self.vae_weight_dtype_combo)

        lora_layers_label = QLabel("LoRA layers")
        lora_layers_label.setStyleSheet("font-weight:bold;")
        advanced_settings_form.addRow(lora_layers_label)

        advanced_settings_form.addRow("Layer filter :", self.lora_layer_filter_combo)

        optimizer_label = QLabel("Optimizer")
        optimizer_label.setStyleSheet("font-weight:bold;")
        advanced_settings_form.addRow(optimizer_label)

        advanced_settings_form.addRow("Optimizer :", self.optimizer_combo)

        # Mission 126 section 2.9/9: visible only in FLUX architecture —
        # see _apply_architecture_to_dtype_fields() below, same
        # visibility mechanism as Text Encoder 2's own label+combo pairs.
        # Every widget here is kept as an instance attribute so its
        # visibility can be toggled as a group, never inferred from
        # QFormLayout row indices.
        self.flow_matching_section_label = QLabel("Flow-matching (FLUX)")
        self.flow_matching_section_label.setStyleSheet("font-weight:bold;")
        advanced_settings_form.addRow(self.flow_matching_section_label)

        self.timestep_distribution_label = QLabel("Timestep distribution :")
        advanced_settings_form.addRow(
            self.timestep_distribution_label, self.timestep_distribution_combo
        )

        self.dynamic_timestep_shifting_label = QLabel("Dynamic timestep shifting :")
        advanced_settings_form.addRow(
            self.dynamic_timestep_shifting_label, self.dynamic_timestep_shifting_combo
        )

        advanced_settings_form.addRow(self.timestep_shift_checkbox)

        self.timestep_shift_label = QLabel("Timestep shift :")
        advanced_settings_form.addRow(self.timestep_shift_label, self.timestep_shift_spinbox)

        layout.addWidget(self.advanced_settings_container)

        self.save_parameters_button = QPushButton("Enregistrer les paramètres d'entraînement")
        self.save_parameters_button.setEnabled(False)
        self.save_parameters_button.clicked.connect(self.save_training_parameters)

        layout.addWidget(self.save_parameters_button)

        # Mission 097: the mission's one orchestration entry point —
        # materializes the Dataset, builds and writes the OneTrainer
        # configuration, never starts OneTrainer (see MISSION_097.md
        # section 7/8 for the explicit boundary).
        self.prepare_config_button = QPushButton("Préparer la configuration OneTrainer")
        self.prepare_config_button.setEnabled(False)
        self.prepare_config_button.clicked.connect(self.prepare_onetrainer_config)

        layout.addWidget(self.prepare_config_button)

        # Read-only analysis of the caption texts the training would use
        # (SDXL only, counted with OneTrainer's own tokenizers in a separate
        # process): never writes to the Workspace, never changes a caption.
        self.check_captions_button = QPushButton("Vérifier les légendes")
        self.check_captions_button.setEnabled(False)
        self.check_captions_button.clicked.connect(self.check_captions)

        layout.addWidget(self.check_captions_button)

        self.caption_check_label = QLabel("")
        self.caption_check_label.setWordWrap(True)

        layout.addWidget(self.caption_check_label)

        # Mission 100: minimal execution UI — Start/Cancel, a coarse
        # state label, and raw stdout/stderr logs. No percentage bar
        # (callback.pipe is not consumed — see MISSION_100.md section
        # 7): if OneTrainer's own tqdm progress text is exploitable, it
        # simply appears as-is in job_log_view below, never parsed.
        job_buttons = QHBoxLayout()

        self.start_training_button = QPushButton("Démarrer l'entraînement")
        self.start_training_button.setEnabled(False)
        self.start_training_button.clicked.connect(self.start_training)

        self.cancel_training_button = QPushButton("Annuler")
        self.cancel_training_button.setEnabled(False)
        self.cancel_training_button.clicked.connect(self.cancel_training)

        job_buttons.addWidget(self.start_training_button)
        job_buttons.addWidget(self.cancel_training_button)

        layout.addLayout(job_buttons)

        self.job_state_label = QLabel("")

        layout.addWidget(self.job_state_label)

        self.job_log_view = QPlainTextEdit()
        self.job_log_view.setReadOnly(True)
        self.job_log_view.setMaximumBlockCount(2000)

        layout.addWidget(self.job_log_view)

        # Mission 103: minimal, persistent list of every TrainingJob of
        # the selected Training — never a log viewer or a monitoring
        # dashboard (MISSION_103.md section 3.2). Read directly from
        # Training.jobs (already Workspace-persisted since Mission 100),
        # no new storage. A single contextual action below acts on
        # whichever Job is currently selected in this list, same
        # established pattern as training_list/delete_button above.
        jobs_label = QLabel("Résultats des entraînements :")
        layout.addWidget(jobs_label)

        self.jobs_list = QListWidget()
        self.jobs_list.currentItemChanged.connect(self._on_job_selection_changed)

        layout.addWidget(self.jobs_list)

        self.import_lora_button = QPushButton("Importer dans la Bibliothèque LoRA centrale")
        self.import_lora_button.setEnabled(False)
        self.import_lora_button.clicked.connect(self.import_selected_job_to_library)

        layout.addWidget(self.import_lora_button)

        # Mission 109: distinct action from the import above — available
        # for any Job whose imported_lora_id still resolves to a real
        # Central Library LoRA, not only right after a fresh import.
        self.use_lora_in_inference_button = QPushButton("Utiliser dans Inference")
        self.use_lora_in_inference_button.setEnabled(False)
        self.use_lora_in_inference_button.clicked.connect(self.use_selected_lora_in_inference)

        layout.addWidget(self.use_lora_in_inference_button)

        # The user's own appraisal of the final LoRA: a declaration that
        # changes the protection of no file (it does not mean "saved",
        # "useless to resume a training" or "deletion authorised").
        self.assess_lora_button = QPushButton("Apprécier le LoRA final…")
        self.assess_lora_button.setEnabled(False)
        self.assess_lora_button.clicked.connect(self.assess_selected_job)

        layout.addWidget(self.assess_lora_button)

        self._refresh_job_controls()

    def create_training(self):

        # Mission 037: must precede the dataset lookup below — otherwise
        # "Aucun dataset disponible" fires when no Workspace is open at
        # all (DatasetManager.datasets is [] in both cases), masking the
        # real cause. See the Mission 037 specification for the full
        # ordering rationale.
        if not self.workspace_manager.opened:
            QMessageBox.warning(
                self,
                "Aucun projet ouvert",
                "Ouvrez ou créez un projet avant de créer une session d'entraînement."
            )
            return

        datasets = self.dataset_manager.list_datasets()

        if not datasets:
            QMessageBox.warning(
                self,
                "Aucun dataset disponible",
                "Créez un dataset avant de créer une session d'entraînement."
            )
            return

        # Labels must stay unique even when two datasets share the same
        # name — the dataset_id fragment disambiguates them. The
        # mapping is local to this dialog, never persisted.
        label_to_id = {
            f"{dataset['name']} [{dataset['dataset_id'][:8]}]": dataset['dataset_id']
            for dataset in datasets
        }
        labels = list(label_to_id.keys())

        label, ok = QInputDialog.getItem(
            self, "Sélectionner un dataset", "Dataset :", labels, 0, False
        )

        if not ok or not label:
            return

        dataset_id = label_to_id[label]

        name, ok = QInputDialog.getText(self, "Nouvelle session", "Nom :")

        if not ok or not name.strip():
            return

        try:
            training = self.training_manager.create(name.strip(), dataset_id)
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer la nouvelle session dans le projet : {exc}\n"
                "La session n'a pas été créée."
            )
            return

        if training is None:
            # TrainingManager.create() now follows the Workspace's
            # principal Character (Mission 026/028), not a manual
            # selection the hidden multi-character UI no longer offers a
            # way to make — this can only fire for the genuine edge case
            # of a Workspace with zero Character at all (workspace_manager
            # is already guaranteed open at this point by the guard above).
            QMessageBox.warning(
                self,
                "Aucun personnage",
                "Ce projet ne possède aucun personnage — créez-en un depuis Characters avant de créer une session d'entraînement."
            )

    def rename_training(self):

        if self._renaming_in_progress:
            return

        active_training = self.training_manager.active_training

        if active_training is None or self._name_editor_owner_id != active_training.training_id:
            self._reload_name_editor()
            return

        self._renaming_in_progress = True
        try:
            try:
                self.training_manager.update_name(self.name_edit.text())
            except WorkspaceManagerError as exc:
                QMessageBox.critical(
                    self,
                    "Erreur",
                    f"Impossible d'enregistrer le renommage dans le projet : {exc}\n"
                    "Le nom précédent a été restauré."
                )
        finally:
            try:
                self._reload_name_editor()
            finally:
                self._renaming_in_progress = False

    def _reload_name_editor(self):
        active_training = self.training_manager.active_training
        if active_training is None:
            self._name_editor_owner_id = None
            self._name_editor_loaded_value = ""
        else:
            self._name_editor_owner_id = active_training.training_id
            self._name_editor_loaded_value = active_training.name
        self.name_edit.setText(self._name_editor_loaded_value)

    def _has_unsaved_name_draft(self, active_training) -> bool:
        return (
            active_training is not None
            and self._name_editor_owner_id == active_training.training_id
            and self.name_edit.text() != self._name_editor_loaded_value
        )

    def delete_training(self):

        item = self.training_list.currentItem()

        if item is None:
            return

        box = QMessageBox(self)
        box.setWindowTitle("Supprimer la session d'entraînement ?")
        # Mission 105: the currently displayed parameter draft belongs to
        # this exact Training only when it is still the loaded one (it
        # always is here — this is the same list item currentItem() just
        # returned) — a single adapted dialog rather than a second,
        # separate confirmation, mirroring LoRAPage.delete_lora()'s intent
        # without stacking two dialogs in a row.
        # Mission 145: delete() now also removes the session's files on
        # disk (previously Domain-only), so the confirmation must say so
        # — while making clear a LoRA already imported into the Central
        # LoRA Library survives, since it lives in its own independent
        # copy from that point on.
        if self._dirty and item.data(Qt.UserRole) == self._loaded_training_id:
            box.setText(
                f"Supprimer la session d'entraînement « {item.text()} » ?\n\n"
                "Cette action supprimera définitivement la session ainsi que "
                "tous ses fichiers et résultats locaux (configurations, "
                "sorties, checkpoints). Les LoRA déjà importées dans la "
                "Bibliothèque LoRA ne sont pas supprimées.\n\n"
                "Cette action est irréversible et les paramètres non "
                "enregistrés de cette session seront perdus."
            )
        else:
            box.setText(
                f"Supprimer la session d'entraînement « {item.text()} » ?\n\n"
                "Cette action supprimera définitivement la session ainsi que "
                "tous ses fichiers et résultats locaux (configurations, "
                "sorties, checkpoints). Les LoRA déjà importées dans la "
                "Bibliothèque LoRA ne sont pas supprimées.\n\n"
                "Cette action est irréversible."
            )
        delete_button = box.addButton("Supprimer", QMessageBox.AcceptRole)
        cancel_button = box.addButton("Annuler", QMessageBox.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()

        if box.clickedButton() is not delete_button:
            return

        # Mission 068: delete() rolls back the Domain removal (and
        # active_training_id) before re-raising on a save() failure —
        # the training stays exactly where it was, so no refresh is
        # needed here beyond informing the user.
        try:
            result = self.training_manager.delete(item.data(Qt.UserRole))
        except TrainingActiveError:
            # Mission 145: delete() refuses on its own, scoped to this
            # Training's own active job — nothing was touched, so no
            # refresh is needed here either, only informing the user.
            QMessageBox.warning(
                self,
                "Entraînement en cours",
                "Impossible de supprimer cette session tant qu'un "
                "entraînement est en cours. Annulez d'abord l'entraînement, "
                "puis réessayez."
            )
            return
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer la suppression dans le projet : {exc}\n"
                "La session d'entraînement n'a pas été supprimée."
            )
            return

        # Mission 145: same non-blocking "partial deletion" convention
        # already established by DatasetsPage.delete_dataset()/
        # LoRAPage.delete_lora()/delete_from_library() (Mission 075/089)
        # — a successful deletion can still leave the Training's own
        # folder only partially cleaned up on disk (best-effort, never
        # rolled back), never presented as a failure of the deletion
        # itself, which already succeeded.
        if result.cleanup_failed:
            QMessageBox.warning(
                self,
                "Suppression partielle",
                "La session d'entraînement a été supprimée du projet, mais "
                "certains fichiers associés n'ont pas pu être supprimés du "
                f"disque (dossier résiduel : {result.residual_path})."
            )

    def on_training_selection_changed(self, current, previous):

        # Mission 063: "Supprimer" must always reflect whether there is
        # currently something to delete — set regardless of the early
        # return just below, unlike training_manager.select() itself.
        self.delete_button.setEnabled(current is not None)
        # Mission 097: same treatment for the two new actions — nothing
        # to save or prepare without an active training.
        self.save_parameters_button.setEnabled(current is not None)
        self.prepare_config_button.setEnabled(current is not None)

        if current is None:
            self._refresh_job_controls()
            return

        # Mission 105: captured now, before any Manager call below can
        # reentrantly trigger update_trainings() -> training_list.clear(),
        # which deletes the underlying C++ QListWidgetItem `current`
        # wraps (e.g. save_training_parameters() calls TrainingManager.
        # update(), which publishes WORKSPACE_SAVED synchronously).
        # Reading current.data() again afterward would then raise. Same
        # precedent as LoRAPage/PromptsPage.
        target_training_id = current.data(Qt.UserRole)

        if self._dirty:
            choice = self._confirm_discard_training_before_switch()

            if choice == QMessageBox.Cancel:
                # Mission 105: training_manager.select() is never called
                # — active_training_id stays untouched. Revert the
                # widget's own native selection (already changed by Qt
                # before this handler ran) back to `previous`, with
                # signals blocked to avoid recursively re-entering this
                # same handler.
                self.training_list.blockSignals(True)
                self.training_list.setCurrentItem(previous)
                self.training_list.blockSignals(False)
                self.delete_button.setEnabled(previous is not None)
                self.save_parameters_button.setEnabled(previous is not None)
                self.prepare_config_button.setEnabled(previous is not None)
                return

            if choice == QMessageBox.Save:
                if not self.save_training_parameters():
                    # save_training_parameters()'s own error dialog is
                    # already shown, and it has already resynced the
                    # fields to the rolled-back Domain state — revert
                    # only the visual selection, exactly like Cancel
                    # above, so the switch itself does not proceed.
                    self.training_list.blockSignals(True)
                    self.training_list.setCurrentItem(previous)
                    self.training_list.blockSignals(False)
                    self.delete_button.setEnabled(previous is not None)
                    self.save_parameters_button.setEnabled(previous is not None)
                    self.prepare_config_button.setEnabled(previous is not None)
                    return

            self._dirty = False

        self.training_manager.select(target_training_id)
        self._refresh_job_controls()

    def _confirm_discard_training_before_switch(self):
        box = QMessageBox(self)
        box.setWindowTitle("Modifications non enregistrées")
        box.setText(
            "Les paramètres d'entraînement actuels contiennent des "
            "modifications non enregistrées. Que souhaitez-vous faire ?"
        )
        box.setStandardButtons(QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        box.setButtonText(QMessageBox.Save, "Enregistrer")
        box.setButtonText(QMessageBox.Discard, "Ignorer les modifications")
        box.setButtonText(QMessageBox.Cancel, "Annuler")
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec()

    def confirm_context_change(self) -> bool:
        """
        Mission 105: same role/contract as LoRAPage.confirm_context_change()
        (Mission 078) — called by MainWindow before a Workspace switch
        (new_project()/open_project()) that would otherwise let
        reset_for_context_change() silently discard an unsaved parameter
        draft once current_workspace is replaced, too late for a genuine
        Save or Cancel. Also reused, same contract, from closeEvent()
        before closing the whole application — after the orthogonal
        confirm_no_active_training() guard (Mission 100): a genuinely
        active Job has produced no result yet, so it cannot be protected
        by any dirty-draft guard.
        """
        if not self._dirty:
            return True

        choice = self._confirm_discard_training_before_switch()

        if choice == QMessageBox.Cancel:
            return False

        if choice == QMessageBox.Save:
            if not self.save_training_parameters():
                # save_training_parameters()'s own error dialog is
                # already shown — never re-inspect _dirty here (it is
                # already False again, resynced to the rolled-back
                # Domain state by the same failure branch).
                return False

        self._dirty = False
        return True

    def update_trainings(self, _payload=None):
        # Mission 105: subscribed (see main_window.py) only to
        # WORKSPACE_SAVED/RENAMED, CHARACTER_CREATED and TRAINING_CREATED/
        # SELECTED/DELETED — WORKSPACE_CREATED/OPENED/CLOSED and
        # CHARACTER_SELECTED/DELETED are handled exclusively by
        # reset_for_context_change() below, and a real Training switch is
        # handled by on_training_selection_changed() before
        # TRAINING_SELECTED is even published — so this dirty-draft
        # protection never depends on subscriber ordering.

        trainings = sorted(
            self.training_manager.list_trainings(),
            key=lambda training: training["name"].lower(),
        )
        active_training_id = self.training_manager.active_training_id

        self.training_list.blockSignals(True)
        self.training_list.clear()

        active_dataset_id = ""
        active_training = None

        for training in trainings:

            item = QListWidgetItem(training["name"])
            item.setData(Qt.UserRole, training["training_id"])

            self.training_list.addItem(item)

            if training["training_id"] == active_training_id:
                self.training_list.setCurrentItem(item)
                active_dataset_id = training["dataset_id"]
                active_training = training

        self.training_list.blockSignals(False)
        # Mission 063: blockSignals() above suppresses currentItemChanged,
        # so setCurrentItem()/clear() never reach on_training_selection_changed()
        # during a rebuild — the buttons' state must be recomputed here.
        has_active = self.training_list.currentItem() is not None
        self.delete_button.setEnabled(has_active)
        self.save_parameters_button.setEnabled(has_active)
        self.prepare_config_button.setEnabled(has_active)

        # General refresh: an in-progress rename draft of the SAME active Training is never overwritten.
        # dataset_label has no draft and is always resynced.
        if not self._has_unsaved_name_draft(self.training_manager.active_training):
            self._reload_name_editor()
        self.dataset_label.setText(self._describe_dataset(active_dataset_id))

        if active_training_id != self._loaded_training_id or not self._dirty:
            # Either the active Training genuinely changed (e.g.
            # TRAINING_DELETED cleared it, or TRAINING_SELECTED/
            # TRAINING_CREATED made a different one active) — the 8
            # parameter fields must reflect the new Training, never the
            # previous one's draft — or nothing is actually dirty, in
            # which case refreshing is harmless and must still reflect a
            # mutation applied directly through TrainingManager.update()
            # outside this Page's own save_training_parameters() (e.g.
            # by another code path or test).
            self._load_training_parameters(active_training)
            self._loaded_training_id = active_training_id
        # else: a real unsaved parameter draft on the still-active
        # Training — non-destructive refresh (e.g. WORKSPACE_SAVED fired
        # by an unrelated Dataset/Character/etc. mutation elsewhere) —
        # the parameter fields are left untouched.

        self._refresh_job_controls()

    def _load_training_parameters(self, active_training):
        # Mission 105: unconditional — bypasses the parameters dirty-
        # state guard on purpose. Called whenever the active Training
        # actually changed (update_trainings()/reset_for_context_change())
        # or by a forced resync (_force_refresh_training_parameters(),
        # used by save_training_parameters()'s failure-rollback path).
        # Mirrors LoRAPage._load_metadata_fields(). Mission 120 extends
        # this to the 3 new parameter fields (batch_size/
        # gradient_accumulation_steps/learning_rate_scheduler), same
        # contract as the 8 pre-existing ones.
        fields = (
            self.base_model_edit,
            self.architecture_combo,
            self.resolution_spinbox,
            self.epochs_spinbox,
            self.learning_rate_spinbox,
            self.lora_rank_spinbox,
            self.lora_alpha_spinbox,
            self.trigger_word_edit,
            self.batch_size_spinbox,
            self.gradient_accumulation_steps_spinbox,
            self.learning_rate_scheduler_combo,
            self.train_dtype_combo,
            self.gradient_checkpointing_combo,
            self.main_model_weight_dtype_combo,
            self.text_encoder_weight_dtype_combo,
            self.text_encoder_2_weight_dtype_combo,
            self.vae_weight_dtype_combo,
            self.optimizer_combo,
            self.text_encoder_stop_training_mode_combo,
            self.text_encoder_stop_training_value_spinbox,
            self.text_encoder_stop_training_unit_combo,
            self.text_encoder_2_stop_training_mode_combo,
            self.text_encoder_2_stop_training_value_spinbox,
            self.text_encoder_2_stop_training_unit_combo,
            self.timestep_distribution_combo,
            self.dynamic_timestep_shifting_combo,
            self.timestep_shift_checkbox,
            self.timestep_shift_spinbox,
        )

        for field in fields:
            field.blockSignals(True)

        self.base_model_edit.setText(active_training["base_model_source"] if active_training else "")

        architecture = active_training["architecture"] if active_training else ""
        index = self.architecture_combo.findText(architecture) if architecture else -1
        self.architecture_combo.setCurrentIndex(index)

        # Mission 097: Training.resolution's own "0 means not yet
        # configured" sentinel (see its docstring) is a Domain-level
        # concept only — resolution_spinbox's range starts at 64 (no
        # real resolution is ever meaningfully below that), so 0 is
        # never displayed literally; a genuinely unset training simply
        # shows 64 until an architecture suggests a real value (see
        # on_architecture_changed() below) or the architect edits it.
        saved_resolution = active_training["resolution"] if active_training else 0
        self.resolution_spinbox.setValue(saved_resolution if saved_resolution else 64)
        self.epochs_spinbox.setValue(active_training["epochs"] if active_training else 1)
        self.learning_rate_spinbox.setValue(active_training["learning_rate"] if active_training else 0.0)
        self.lora_rank_spinbox.setValue(active_training["lora_rank"] if active_training else 1)
        self.lora_alpha_spinbox.setValue(active_training["lora_alpha"] if active_training else 0.0)
        self.trigger_word_edit.setText(active_training["trigger_word"] if active_training else "")

        # Mission 120: unlike resolution above, 0 is displayed literally
        # here (via setSpecialValueText("(non configuré)")) — there is
        # no architecture-suggested fallback for either field, so the
        # Domain's own "not configured" sentinel is shown as-is.
        self.batch_size_spinbox.setValue(active_training["batch_size"] if active_training else 0)
        self.gradient_accumulation_steps_spinbox.setValue(
            active_training["gradient_accumulation_steps"] if active_training else 0
        )

        onetrainer_settings = active_training["onetrainer_settings"] if active_training else {}
        learning_rate_scheduler = onetrainer_settings.get("learning_rate_scheduler", "")
        scheduler_index = self.learning_rate_scheduler_combo.findData(learning_rate_scheduler)
        self.learning_rate_scheduler_combo.setCurrentIndex(scheduler_index if scheduler_index != -1 else 0)

        # Mission 121: real persisted values for the two mutually-
        # exclusive main-model drafts are both loaded here, independent
        # of which one is currently displayed — _apply_architecture_to_
        # dtype_fields() below (reset_incompatible=False, this is a
        # genuine reload, never a user-driven switch) then picks the
        # right one to show for this Training's own architecture,
        # without discarding the other's real stored value.
        self._unet_weight_dtype_draft = onetrainer_settings.get("unet_weight_dtype", "")
        self._transformer_weight_dtype_draft = onetrainer_settings.get("transformer_weight_dtype", "")

        # Mission 131 section 8: the draft is always set to the real
        # Domain value first, unconditionally of whether the combo can
        # represent it — findData()/setCurrentIndex() below only ever
        # decide what is DISPLAYED (falling back to "(non configuré)"
        # when the value is not in this combo's UI-safe list), they
        # never feed back into the draft. This is what
        # save_training_parameters() now persists instead of
        # combo.currentData() (MISSION_131.md section 8/11) — a legacy
        # invalid value (e.g. train_dtype="NFLOAT_4") or an advanced
        # translator-valid value this UI does not expose (e.g.
        # transformer_weight_dtype="GGUF") survives untouched through
        # this reload and any subsequent Save that does not genuinely
        # edit this specific field.
        self._train_dtype_draft = onetrainer_settings.get("train_dtype", "")
        train_dtype_index = self.train_dtype_combo.findData(self._train_dtype_draft)
        self.train_dtype_combo.setCurrentIndex(train_dtype_index if train_dtype_index != -1 else 0)

        gradient_checkpointing_mode = onetrainer_settings.get("gradient_checkpointing_mode", "")
        gradient_checkpointing_index = self.gradient_checkpointing_combo.findData(
            gradient_checkpointing_mode
        )
        self.gradient_checkpointing_combo.setCurrentIndex(
            gradient_checkpointing_index if gradient_checkpointing_index != -1 else 0
        )

        self._text_encoder_weight_dtype_draft = onetrainer_settings.get("text_encoder_weight_dtype", "")
        text_encoder_index = self.text_encoder_weight_dtype_combo.findData(
            self._text_encoder_weight_dtype_draft
        )
        self.text_encoder_weight_dtype_combo.setCurrentIndex(
            text_encoder_index if text_encoder_index != -1 else 0
        )

        self._text_encoder_2_weight_dtype_draft = onetrainer_settings.get(
            "text_encoder_2_weight_dtype", ""
        )
        text_encoder_2_index = self.text_encoder_2_weight_dtype_combo.findData(
            self._text_encoder_2_weight_dtype_draft
        )
        self.text_encoder_2_weight_dtype_combo.setCurrentIndex(
            text_encoder_2_index if text_encoder_2_index != -1 else 0
        )

        self._vae_weight_dtype_draft = onetrainer_settings.get("vae_weight_dtype", "")
        vae_index = self.vae_weight_dtype_combo.findData(self._vae_weight_dtype_draft)
        self.vae_weight_dtype_combo.setCurrentIndex(vae_index if vae_index != -1 else 0)

        # Mission 124: text_encoder_train/text_encoder_2_train — the
        # dict value is already a real None/True/False (this reads
        # Training.to_dict()'s own already-typed nested dict, never raw
        # disk JSON), so findData() matches exactly without any
        # fallback-to-index-0 ambiguity between "not configured" and
        # "value not representable here" (unlike optimizer/scheduler,
        # every real value here IS representable).
        text_encoder_train = onetrainer_settings.get("text_encoder_train")
        self.text_encoder_train_combo.setCurrentIndex(
            self.text_encoder_train_combo.findData(text_encoder_train)
        )

        text_encoder_2_train = onetrainer_settings.get("text_encoder_2_train")
        self.text_encoder_2_train_combo.setCurrentIndex(
            self.text_encoder_2_train_combo.findData(text_encoder_2_train)
        )

        # Mission 128: text_encoder_stop_training_mode/_after (and their
        # text_encoder_2_ counterparts) — mode/"" maps directly onto the
        # mode combo's own "" / "NEVER" entries; "EPOCH"/"STEP" instead
        # select the shared "Arrêter après" sentinel entry plus the real
        # unit in the paired unit combo. A missing/invalid *_after for
        # "EPOCH"/"STEP" (never producible by this page itself, only by
        # a hand-edited project.json) defensively falls back to 1 rather
        # than crashing this reload — build_training_config() is the
        # only place that ever rejects that combination as invalid.
        self._load_stop_training_widgets(
            onetrainer_settings.get("text_encoder_stop_training_mode", ""),
            onetrainer_settings.get("text_encoder_stop_training_after"),
            self.text_encoder_stop_training_mode_combo,
            self.text_encoder_stop_training_value_spinbox,
            self.text_encoder_stop_training_unit_combo,
        )
        self._load_stop_training_widgets(
            onetrainer_settings.get("text_encoder_2_stop_training_mode", ""),
            onetrainer_settings.get("text_encoder_2_stop_training_after"),
            self.text_encoder_2_stop_training_mode_combo,
            self.text_encoder_2_stop_training_value_spinbox,
            self.text_encoder_2_stop_training_unit_combo,
        )

        lora_layer_filter = onetrainer_settings.get("lora_layer_filter", "")
        lora_layer_filter_index = self.lora_layer_filter_combo.findData(lora_layer_filter)
        self.lora_layer_filter_combo.setCurrentIndex(
            lora_layer_filter_index if lora_layer_filter_index != -1 else 0
        )

        # Mission 122: optimizer discriminant lives one level deeper,
        # under onetrainer_settings["optimizer_settings"]["optimizer"] —
        # never confused with the flat dtype/scheduler fields above. A
        # value stored outside the 3 UI-proposed choices (e.g. via
        # extra_overrides-era hand editing, or a future wider UI) falls
        # back to index 0 ("(non configuré)") in this combo only —
        # never lost at the Domain level, only not representable here.
        optimizer_settings = onetrainer_settings.get("optimizer_settings", {})
        optimizer = optimizer_settings.get("optimizer", "") if isinstance(optimizer_settings, dict) else ""
        optimizer_index = self.optimizer_combo.findData(optimizer)
        self.optimizer_combo.setCurrentIndex(optimizer_index if optimizer_index != -1 else 0)

        # Mission 132 section 5: draft always holds the real Domain
        # value first, even when it is not representable in the combo
        # (a legacy/invalid value, or a value outside the 7 exposed
        # here) — same pattern as the Mission 131 dtype drafts above.
        self._timestep_distribution_draft = onetrainer_settings.get("timestep_distribution", "")
        timestep_distribution_index = self.timestep_distribution_combo.findData(
            self._timestep_distribution_draft
        )
        self.timestep_distribution_combo.setCurrentIndex(
            timestep_distribution_index if timestep_distribution_index != -1 else 0
        )

        # dynamic_timestep_shifting/timestep_shift — same already-typed
        # None/True/False (resp. None/float) precedent as
        # text_encoder_train above: this reads Training.to_dict()'s own
        # already-typed nested dict, never raw disk JSON, so findData()
        # matches exactly. timestep_shift has no combo — the checkbox
        # reflects "configured or not" and the spinbox reflects the
        # value, restored independently of dynamic_timestep_shifting's
        # own value (MISSION_126.md section 2.8: configuring one never
        # mutates the other).
        dynamic_timestep_shifting = onetrainer_settings.get("dynamic_timestep_shifting")
        self.dynamic_timestep_shifting_combo.setCurrentIndex(
            self.dynamic_timestep_shifting_combo.findData(dynamic_timestep_shifting)
        )

        timestep_shift = onetrainer_settings.get("timestep_shift")
        self.timestep_shift_checkbox.setChecked(timestep_shift is not None)
        self.timestep_shift_spinbox.setValue(timestep_shift if timestep_shift is not None else 1.0)

        # Reflects the right main-model field/label/Text-Encoder-2
        # visibility for this Training's own architecture — never a
        # reset, this is a genuine reload of already-persisted values.
        self._apply_architecture_to_dtype_fields(architecture, reset_incompatible=False)

        for field in fields:
            field.blockSignals(False)

        # Mission 126 section 8: blockSignals() above suppressed the
        # currentIndexChanged/toggled handlers that would normally keep
        # timestep_shift's enabled state in sync — recomputed explicitly
        # once here instead, after every field reflects the reloaded
        # Training.
        self._apply_dynamic_timestep_shifting_ui_state()

        # Mission 128: same reasoning as timestep_shift above —
        # blockSignals() suppressed _on_text_encoder_stop_training_mode_
        # changed()/_on_text_encoder_2_stop_training_mode_changed(),
        # recomputed explicitly here instead.
        self._apply_stop_training_ui_state(
            self.text_encoder_stop_training_mode_combo,
            self.text_encoder_stop_training_value_spinbox,
            self.text_encoder_stop_training_unit_combo,
        )
        self._apply_stop_training_ui_state(
            self.text_encoder_2_stop_training_mode_combo,
            self.text_encoder_2_stop_training_value_spinbox,
            self.text_encoder_2_stop_training_unit_combo,
        )

        self._dirty = False

    def _load_stop_training_widgets(self, mode: str, after, mode_combo, value_spinbox, unit_combo):
        """
        Mission 128: shared loading logic for text_encoder_/
        text_encoder_2_ stop-training widgets — translates the Domain's
        real OneTrainer-shaped mode ("" / "NEVER" / "EPOCH" / "STEP")
        into this page's own 3-state UI (Non configuré / Toujours
        entraîner / Arrêter après), with the real unit and value
        restored into the paired combo/spinbox whenever mode is
        "EPOCH"/"STEP".

        For "" / "NEVER", value_spinbox is explicitly reset to 1 (its own
        minimum, a purely dormant visual default — never written to the
        Domain by _resolve_stop_training_mode_and_after(), which already
        ignores this spinbox entirely outside "Arrêter après") — this
        reload is the one moment a stale number left over from whichever
        Training was displayed before this one must never survive onto
        the page for a Training whose own real after is None. Contrast
        with switching the mode combo live within the same already-
        loaded Training (never routed through this method), where the
        spinbox is deliberately left untouched — see
        _apply_stop_training_ui_state()'s own docstring.
        """
        if mode in ("EPOCH", "STEP"):
            mode_combo.setCurrentIndex(mode_combo.findData(_STOP_TRAINING_STOP_AFTER))
            unit_combo.setCurrentIndex(unit_combo.findData(mode))
            value_spinbox.setValue(
                after
                if isinstance(after, int) and not isinstance(after, bool) and after >= 1
                else 1
            )
        else:
            index = mode_combo.findData(mode)
            mode_combo.setCurrentIndex(index if index != -1 else 0)
            value_spinbox.setValue(1)

    def _resolve_stop_training_mode_and_after(self, mode_combo, value_spinbox, unit_combo):
        """
        Mission 128: translates this page's own 3-state UI back into the
        real OneTrainer-shaped (mode, after) pair TrainingManager.update()
        expects. "" and "NEVER" always resolve to after=None regardless
        of whatever number the (disabled) value spinbox still displays —
        this is the one place that guarantees switching away from
        "Arrêter après" and saving always resets after to None in the
        Domain (MISSION_128.md section 13), never a stale resurrection.
        """
        mode_data = mode_combo.currentData()
        if mode_data == _STOP_TRAINING_STOP_AFTER:
            return unit_combo.currentData(), value_spinbox.value()
        return mode_data, None

    def _force_refresh_training_parameters(self):
        # Mission 105: bypasses the dirty-state guard entirely — used by
        # save_training_parameters()'s failure-rollback path, which must
        # always reflect the just-restored Domain state, never a stale
        # or rejected view. Mirrors LoRAPage._force_refresh_lora(),
        # scoped to the parameter fields only (training_list/name_edit/
        # dataset_label never change on this failure).
        active_training_id = self.training_manager.active_training_id
        active_training = None
        if active_training_id is not None:
            for training in self.training_manager.list_trainings():
                if training["training_id"] == active_training_id:
                    active_training = training
                    break

        self._load_training_parameters(active_training)
        self._loaded_training_id = active_training_id

    def reset_for_context_change(self, _payload=None):
        """
        Mission 105: subscribed by MainWindow to WORKSPACE_CREATED/
        OPENED/CLOSED and CHARACTER_SELECTED/DELETED — never to
        update_trainings()'s own events. A naive active_training_id vs
        _loaded_training_id comparison would wrongly read None == None
        as "nothing changed" when switching between two Workspaces that
        both happen to leave no Training active — silently carrying a
        stray draft across a genuine Workspace/Character switch. This
        method is therefore the sole, unconditional Presentation path
        for these 5 events, mirroring LoRAPage.reset_for_context_change()
        (Mission 078). The Training list is then rebuilt from
        TrainingManager through update_trainings() (see the end of this
        method), exactly as DatasetsPage.reset_for_context_change() does.
        """
        self.training_list.blockSignals(True)
        self.training_list.clear()
        self.training_list.blockSignals(False)

        self.delete_button.setEnabled(False)
        self.save_parameters_button.setEnabled(False)
        self.prepare_config_button.setEnabled(False)

        # A real context reset never carries a name draft across: unconditional resync.
        self._reload_name_editor()
        self.dataset_label.setText("")

        self._load_training_parameters(None)
        self._loaded_training_id = None

        # Mission 161: hygiene only, never a correctness requirement —
        # is_training_active()'s scan is already identity-scoped to the
        # current context (self.training_manager.trainings), so a
        # deferred Job belonging to a Workspace/Character just left
        # behind can never be encountered by a future scan regardless.
        self._deferred_job_id = None

        # An analysis in flight is stopped (its helper process is killed) and a
        # result of the caption length check never survives a context change.
        self._abandon_caption_check("")
        self._last_caption_check = None
        self._caption_check_note = ""

        self._refresh_job_controls()

        # The list cleared above is rebuilt from the Manager for the new
        # context. No Training is active after a context change, so
        # update_trainings() selects none and leaves the Training-bound
        # buttons disabled; it never writes to the Workspace.
        self.update_trainings()

    def check_captions(self):
        """
        Starts the read-only caption length analysis of the selected training.
        The interface stays responsive: the counting runs in a worker (a separate
        process with OneTrainer's Python, bounded delay, offline, CPU only).
        """
        if self._caption_check_worker is not None:
            return

        training_id = self.training_manager.active_training_id
        inputs = self.training_manager.caption_analysis_inputs(training_id) if training_id is not None else None
        if inputs is None:
            QMessageBox.warning(
                self,
                "Vérification impossible",
                "Les légendes de cette session ne peuvent pas être lues "
                "(session ou dataset introuvable).",
            )
            return

        onetrainer_path = self.application_settings_manager.settings.onetrainer_path
        self._caption_check_note = ""
        self._caption_check_serial += 1
        self._caption_check_expected = fingerprint_caption_inputs(
            inputs["training_id"], inputs["architecture"], inputs["items"],
            inputs["dataset_id"], onetrainer_path,
        )
        worker = CaptionCheckWorker(onetrainer_path, inputs, self._caption_check_serial)
        worker.finished_with_report.connect(self._on_caption_check_finished)
        # If this page is destroyed while the analysis runs, the helper process is
        # stopped and no result is delivered anywhere.
        self.destroyed.connect(worker.cancel)
        self._caption_check_worker = worker
        self._refresh_caption_check_controls()
        worker.start()

    def _on_caption_check_finished(self, serial, report):
        worker = self._caption_check_worker
        if worker is None or serial != self._caption_check_serial:
            return   # an analysis that was abandoned or replaced: its result is never applied
        self._caption_check_worker = None
        worker.deleteLater()

        if not self._caption_report_is_current(report):
            self._last_caption_check = None
            self._caption_check_note = (
                "Vérification abandonnée : la session ou les légendes ont changé pendant l'analyse. "
                "Relancez-la."
            )
            self._refresh_caption_check_controls()
            return

        self._last_caption_check = report
        self._refresh_caption_check_controls()
        dialog = CaptionCheckDialog(report, is_current=lambda: self._caption_report_is_current(report), parent=self)
        dialog.exec()

    def _abandon_caption_check(self, note):
        """Stops the analysis in flight, if any: kills its helper process and drops whatever it would deliver."""
        worker = self._caption_check_worker
        if worker is None:
            return
        self._caption_check_worker = None
        self._caption_check_serial += 1
        worker.cancel()
        worker.deleteLater()
        self._caption_check_note = note

    def _current_caption_fingerprint(self, training_id):
        """Fingerprint of what an analysis of `training_id` would cover right now, or None."""
        inputs = self.training_manager.caption_analysis_inputs(training_id)
        if inputs is None:
            return None
        return fingerprint_caption_inputs(
            inputs["training_id"], inputs["architecture"], inputs["items"],
            inputs["dataset_id"], self.application_settings_manager.settings.onetrainer_path,
        )

    def _caption_report_is_current(self, report) -> bool:
        """
        True only while the selected session, its Dataset, its architecture, the
        exact texts analyzed and the OneTrainer installation used are unchanged.
        """
        active_training_id = self.training_manager.active_training_id
        if active_training_id is None or active_training_id != report.training_id:
            return False
        return self._current_caption_fingerprint(active_training_id) == report.fingerprint

    def _refresh_caption_check_controls(self):
        worker = self._caption_check_worker
        if worker is not None:
            active_training_id = self.training_manager.active_training_id
            if (
                active_training_id is None
                or self._current_caption_fingerprint(active_training_id) != self._caption_check_expected
            ):
                self._abandon_caption_check(
                    "Vérification abandonnée : la session ou les légendes ont changé pendant l'analyse. "
                    "Relancez-la."
                )

        running = self._caption_check_worker is not None
        has_selected_training = self.training_manager.active_training_id is not None
        self.check_captions_button.setEnabled(has_selected_training and not running)
        self.check_captions_button.setText(
            "Vérification des légendes en cours…" if running else "Vérifier les légendes"
        )

        if running:
            self.caption_check_label.setText(
                "Comptage des jetons en cours (processus OneTrainer, quelques dizaines de secondes)…"
            )
            return

        report = self._last_caption_check
        if report is None:
            self.caption_check_label.setText(self._caption_check_note)
            return

        balance = (
            f"{report.count(STATUS_OK)} conforme(s) (longueur), {report.count(STATUS_TOO_LONG)} trop longue(s), "
            f"{report.count(STATUS_UNVERIFIABLE)} non vérifiable(s)"
        )
        if report.all_conform:
            balance += " : aucune longueur excessive"
        elif not report.complete:
            balance += " : bilan incomplet"

        if self._caption_report_is_current(report):
            self.caption_check_label.setText(f"Dernière vérification — {balance}.")
        else:
            self.caption_check_label.setText(
                f"Dernière vérification obsolète (session, dataset, légendes, mot déclencheur ou architecture "
                f"modifiés) — {balance}. Relancez la vérification."
            )

    def _describe_dataset(self, dataset_id):

        if not dataset_id:
            return ""

        for dataset in self.dataset_manager.list_datasets():
            if dataset["dataset_id"] == dataset_id:
                return f"Dataset : {dataset['name']} [{dataset_id[:8]}]"

        return f"Dataset introuvable [{dataset_id}]"

    def browse_base_model_source(self):
        # Mission 097 section 3.3: only the local-file form is actively
        # exposed by this mission's UI — a Diffusers folder or a Hugging
        # Face identifier both remain reachable by typing/pasting
        # directly into base_model_edit, deliberately not offered a
        # dedicated picker here (see MISSION_097.md section 3.3 for the
        # scope decision).
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Sélectionner un modèle de base",
            "",
            "Modèles (*.safetensors *.ckpt)"
        )

        if not file_path:
            return

        self.base_model_edit.setText(file_path)

    def on_architecture_changed(self, architecture):
        # Mission 097 section 3.7: only ever fires on a genuine user
        # selection — update_trainings()/_load_training_parameters()
        # block this signal while reloading a training's own saved
        # architecture, so a stored resolution is never silently
        # overwritten by this suggestion, and a programmatic reload
        # never marks the form dirty by itself.
        #
        # Mission 105: marks the form dirty here rather than adding a
        # second connection to currentTextChanged — this is the only
        # place that signal is (and needs to be) handled.
        self._dirty = True

        suggested_resolution = _SUGGESTED_RESOLUTION_BY_ARCHITECTURE.get(architecture)
        if suggested_resolution is not None:
            self.resolution_spinbox.setValue(suggested_resolution)

        self._apply_architecture_to_dtype_fields(architecture, reset_incompatible=True)

    def _apply_architecture_to_dtype_fields(self, architecture: str, reset_incompatible: bool):
        """
        Mission 121 section 3.3/7: recomputes, for the given
        architecture, (1) which of the two mutually-exclusive "main
        model" components applies (unet for SD15/SDXL, transformer for
        FLUX) and its row label, and (2) whether Text Encoder 2 is a
        real component for this architecture (absent for SD15).

        When `reset_incompatible` is True (a genuine user-driven
        architecture change, never a programmatic reload of an already-
        saved Training — see _load_training_parameters() below, which
        calls this with False), the two mutually-exclusive main-model
        drafts (unet_weight_dtype/transformer_weight_dtype) are reset
        exactly as before — a genuinely different problem than the one
        below, out of scope for Mission 129 (MISSION_129.md section 14).

        Mission 129 section 7: every other field this method toggles
        visibility for (text_encoder_2_weight_dtype/_train, the three
        flow-matching fields) is deliberately never reset here anymore —
        only `.setVisible()` changes. Their Domain-backed value survives
        a temporary architecture switch unchanged, restored to view
        exactly as it was the moment the architecture becomes compatible
        again — never resurfacing a stale value, because it was never
        cleared to begin with. build_training_config() is the one and
        only place that keeps these fields out of the JSON while
        architecture-incompatible (see src/engines/onetrainer_config.py).
        """
        new_main_model_field = (
            "transformer_weight_dtype"
            if architecture == TRAINING_ARCHITECTURE_FLUX
            else "unet_weight_dtype"
        )

        if reset_incompatible and new_main_model_field != self._main_model_dtype_field:
            if self._main_model_dtype_field == "unet_weight_dtype":
                self._unet_weight_dtype_draft = ""
            else:
                self._transformer_weight_dtype_draft = ""

        self._main_model_dtype_field = new_main_model_field

        self.main_model_weight_dtype_label.setText(
            "Transformer weight dtype :"
            if new_main_model_field == "transformer_weight_dtype"
            else "UNet weight dtype :"
        )

        active_draft = (
            self._transformer_weight_dtype_draft
            if new_main_model_field == "transformer_weight_dtype"
            else self._unet_weight_dtype_draft
        )
        index = self.main_model_weight_dtype_combo.findData(active_draft)
        self.main_model_weight_dtype_combo.setCurrentIndex(index if index != -1 else 0)

        text_encoder_2_applies = architecture != TRAINING_ARCHITECTURE_SD15
        self.text_encoder_2_weight_dtype_label.setVisible(text_encoder_2_applies)
        self.text_encoder_2_weight_dtype_combo.setVisible(text_encoder_2_applies)
        # Mission 124: text_encoder_2_train follows exactly the same
        # architecture-driven visibility as its dtype sibling above —
        # never a second architecture check.
        self.text_encoder_2_train_label.setVisible(text_encoder_2_applies)
        self.text_encoder_2_train_combo.setVisible(text_encoder_2_applies)

        # Mission 128 section 10 / Mission 129: same architecture-driven
        # VISIBILITY rule as text_encoder_2_train above. Hiding these
        # widgets for SD1.5 never touches their Domain-backed value — a
        # temporary switch away from SDXL/FLUX and back restores exactly
        # what was there before. Mission 129 section 7 extends this same
        # never-reset guarantee to text_encoder_2_weight_dtype/_train
        # above (see the removed reset block that used to sit here —
        # MISSION_129.md section 7/14 for the documented harmonization).
        self.text_encoder_2_stop_training_label.setVisible(text_encoder_2_applies)
        self.text_encoder_2_stop_training_mode_combo.setVisible(text_encoder_2_applies)
        self.text_encoder_2_stop_training_value_spinbox.setVisible(text_encoder_2_applies)
        self.text_encoder_2_stop_training_unit_combo.setVisible(text_encoder_2_applies)

        # Mission 126 section 2.9/9: the "Flow-matching (FLUX)" section
        # follows the same architecture-driven visibility rule as
        # Text Encoder 2 above — visible only in FLUX, invisible (never
        # destroyed) for SD1.5/SDXL.
        flow_matching_applies = architecture == TRAINING_ARCHITECTURE_FLUX
        for widget in (
            self.flow_matching_section_label,
            self.timestep_distribution_label,
            self.timestep_distribution_combo,
            self.dynamic_timestep_shifting_label,
            self.dynamic_timestep_shifting_combo,
            self.timestep_shift_checkbox,
            self.timestep_shift_label,
            self.timestep_shift_spinbox,
        ):
            widget.setVisible(flow_matching_applies)

    def _on_main_model_weight_dtype_changed(self, _index=None):
        # Mission 121: writes the edited value into whichever of the
        # two mutually-exclusive drafts is currently active — never
        # both, never the wrong one.
        value = self.main_model_weight_dtype_combo.currentData()
        if self._main_model_dtype_field == "unet_weight_dtype":
            self._unet_weight_dtype_draft = value
        else:
            self._transformer_weight_dtype_draft = value
        self._on_training_parameters_changed()

    # Mission 131 section 9/10: the four handlers below are the only
    # place these four drafts are ever written outside of a programmatic
    # reload — each fires exclusively on a genuine, unblocked
    # currentIndexChanged (never during _load_training_parameters()'s
    # blockSignals(True) window, never during an architecture switch,
    # which only touches main_model_weight_dtype_combo's own drafts
    # above). Selecting "(non configuré)" explicitly is itself a real
    # user action here — currentData() then returns "", which is
    # correctly written as the new draft, deliberately discarding
    # whatever legacy value the draft held before.
    def _on_train_dtype_changed(self, _index=None):
        self._train_dtype_draft = self.train_dtype_combo.currentData()
        self._on_training_parameters_changed()

    def _on_text_encoder_weight_dtype_changed(self, _index=None):
        self._text_encoder_weight_dtype_draft = self.text_encoder_weight_dtype_combo.currentData()
        self._on_training_parameters_changed()

    def _on_text_encoder_2_weight_dtype_changed(self, _index=None):
        self._text_encoder_2_weight_dtype_draft = self.text_encoder_2_weight_dtype_combo.currentData()
        self._on_training_parameters_changed()

    def _on_vae_weight_dtype_changed(self, _index=None):
        self._vae_weight_dtype_draft = self.vae_weight_dtype_combo.currentData()
        self._on_training_parameters_changed()

    def _on_timestep_distribution_changed(self, _index=None):
        self._timestep_distribution_draft = self.timestep_distribution_combo.currentData()
        self._on_training_parameters_changed()

    def _apply_dynamic_timestep_shifting_ui_state(self):
        """
        Mission 126 section 8: purely visual, never touches any Domain
        value. When dynamic_timestep_shifting is Activé (True),
        OneTrainer ignores timestep_shift's own value at runtime — the
        checkbox and spinbox are disabled to reflect that, but neither
        is unchecked/cleared: the previously entered value stays intact
        in the Domain and becomes editable again the moment
        dynamic_timestep_shifting is set back to Désactivé/Non
        configuré. Called on every genuine edit of either control, and
        once explicitly after a programmatic reload (blockSignals()
        during _load_training_parameters() suppresses the signals that
        would otherwise trigger this).
        """
        dynamic_active = self.dynamic_timestep_shifting_combo.currentData() is True
        self.timestep_shift_checkbox.setEnabled(not dynamic_active)
        self.timestep_shift_spinbox.setEnabled(
            self.timestep_shift_checkbox.isChecked() and not dynamic_active
        )

    def _on_dynamic_timestep_shifting_changed(self, _index=None):
        # Mission 126 section 8: a genuine user edit — recomputes the
        # timestep_shift controls' enabled state and marks the form
        # dirty, same two-step pattern as
        # _on_main_model_weight_dtype_changed() above.
        self._apply_dynamic_timestep_shifting_ui_state()
        self._on_training_parameters_changed()

    def _on_timestep_shift_checkbox_toggled(self, _checked=None):
        # Mission 126 section 7: toggling "Configurer le timestep shift"
        # is itself a real, dirty-marking Domain edit (checked ->
        # Domain becomes the spinbox's value; unchecked -> Domain
        # becomes None) — never confused with the purely-visual
        # disabling driven by dynamic_timestep_shifting above.
        self._apply_dynamic_timestep_shifting_ui_state()
        self._on_training_parameters_changed()

    def _apply_stop_training_ui_state(self, mode_combo, value_spinbox, unit_combo):
        """
        Mission 128 section 12: purely visual, never touches any Domain
        value — same "recompute enabled state from a combo, never mutate
        anything else" discipline as
        _apply_dynamic_timestep_shifting_ui_state() above. Value/Unit are
        only meaningful (and only enabled) while "Arrêter après" is the
        selected mode; switching away from it never clears the spinbox's
        displayed number — the real Domain value is always computed fresh
        from the mode combo's own current selection in
        save_training_parameters(), never from whatever the spinbox
        happens to still display.
        """
        stop_after_selected = mode_combo.currentData() == _STOP_TRAINING_STOP_AFTER
        value_spinbox.setEnabled(stop_after_selected)
        unit_combo.setEnabled(stop_after_selected)

    def _on_text_encoder_stop_training_mode_changed(self, _index=None):
        self._apply_stop_training_ui_state(
            self.text_encoder_stop_training_mode_combo,
            self.text_encoder_stop_training_value_spinbox,
            self.text_encoder_stop_training_unit_combo,
        )
        self._on_training_parameters_changed()

    def _on_text_encoder_2_stop_training_mode_changed(self, _index=None):
        self._apply_stop_training_ui_state(
            self.text_encoder_2_stop_training_mode_combo,
            self.text_encoder_2_stop_training_value_spinbox,
            self.text_encoder_2_stop_training_unit_combo,
        )
        self._on_training_parameters_changed()

    def _on_advanced_settings_toggled(self, checked: bool):
        # Mission 121 section 7: purely visual — never touches any
        # field value, never marks the form dirty (this is the only
        # handler connected to `toggled`; each dtype combo's own
        # currentIndexChanged is what marks dirty on a genuine edit).
        self.advanced_settings_container.setVisible(checked)
        self.advanced_settings_toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)

    def _on_training_parameters_changed(self, _value=None):
        # Mission 105: connected to the textChanged/valueChanged/
        # currentIndexChanged signal of each parameter widget except
        # architecture_combo (handled directly by on_architecture_
        # changed() above) — Mission 120 connects its 3 new widgets the
        # same way. Never
        # fires during a programmatic load protected by
        # _load_training_parameters()'s blockSignals() — genuine user
        # editing (including browse_base_model_source()'s setText()) is
        # the only way this can run.
        self._dirty = True

    def save_training_parameters(self) -> bool:
        """
        Mission 105: returns True only on genuine success. On failure,
        the pre-existing (Mission 097) contract resyncs the widgets to
        the just-rolled-back Domain state and informs the user their
        edit was not kept — the same "discard and resync" contract
        LoRAPage.save_metadata() already uses, unlike PromptsPage.
        save_text()'s "preserve the draft" contract. This means _dirty
        ends up False either way (there is genuinely nothing left
        unsaved once the widgets reflect reality again) — callers that
        need to distinguish success from failure (prepare_onetrainer_
        config()/start_training() below) must check this return value,
        never re-inspect _dirty afterward.
        """

        if self.training_manager.active_training_id is None:
            return False

        architecture = self.architecture_combo.currentText()

        text_encoder_stop_training_mode, text_encoder_stop_training_after = (
            self._resolve_stop_training_mode_and_after(
                self.text_encoder_stop_training_mode_combo,
                self.text_encoder_stop_training_value_spinbox,
                self.text_encoder_stop_training_unit_combo,
            )
        )
        text_encoder_2_stop_training_mode, text_encoder_2_stop_training_after = (
            self._resolve_stop_training_mode_and_after(
                self.text_encoder_2_stop_training_mode_combo,
                self.text_encoder_2_stop_training_value_spinbox,
                self.text_encoder_2_stop_training_unit_combo,
            )
        )

        try:
            self.training_manager.update(
                base_model_source=self.base_model_edit.text(),
                architecture=architecture,
                resolution=self.resolution_spinbox.value(),
                epochs=self.epochs_spinbox.value(),
                learning_rate=self.learning_rate_spinbox.value(),
                lora_rank=self.lora_rank_spinbox.value(),
                lora_alpha=self.lora_alpha_spinbox.value(),
                trigger_word=self.trigger_word_edit.text(),
                batch_size=self.batch_size_spinbox.value(),
                gradient_accumulation_steps=self.gradient_accumulation_steps_spinbox.value(),
                learning_rate_scheduler=self.learning_rate_scheduler_combo.currentData(),
                # Mission 121/131: all five dtype fields plus train_dtype
                # are persisted from their own tracked draft, never from
                # a combo's currentData() directly — a combo only ever
                # reflects what CAN be displayed, while the draft is the
                # canonical Domain value even when the combo currently
                # shows "(non configuré)" for a value it cannot represent
                # (MISSION_131.md section 8/9/10). unet_weight_dtype/
                # transformer_weight_dtype both being written on every
                # Save (only one is ever visible/edited at a time) is the
                # original Mission 121 rationale, now shared by all four
                # of the newer drafts below.
                train_dtype=self._train_dtype_draft,
                gradient_checkpointing_mode=self.gradient_checkpointing_combo.currentData(),
                unet_weight_dtype=self._unet_weight_dtype_draft,
                transformer_weight_dtype=self._transformer_weight_dtype_draft,
                text_encoder_weight_dtype=self._text_encoder_weight_dtype_draft,
                text_encoder_2_weight_dtype=self._text_encoder_2_weight_dtype_draft,
                vae_weight_dtype=self._vae_weight_dtype_draft,
                optimizer=self.optimizer_combo.currentData(),
                text_encoder_train=self.text_encoder_train_combo.currentData(),
                text_encoder_2_train=self.text_encoder_2_train_combo.currentData(),
                # Mission 128: the mode/after pair actually sent is
                # computed fresh from each mode combo's own current
                # selection, never from whatever the value spinbox still
                # displays when it is disabled — "" / "NEVER" always send
                # after=None regardless of the spinbox's leftover
                # content (see _resolve_stop_training_mode_and_after()),
                # exactly the guarantee MISSION_128.md section 13
                # requires (switching away from "Arrêter après" and
                # saving always resets after to None in the Domain).
                text_encoder_stop_training_mode=text_encoder_stop_training_mode,
                text_encoder_stop_training_after=text_encoder_stop_training_after,
                text_encoder_2_stop_training_mode=text_encoder_2_stop_training_mode,
                text_encoder_2_stop_training_after=text_encoder_2_stop_training_after,
                lora_layer_filter=self.lora_layer_filter_combo.currentData(),
                timestep_distribution=self._timestep_distribution_draft,
                dynamic_timestep_shifting=self.dynamic_timestep_shifting_combo.currentData(),
                # Mission 126 section 7: the checkbox is the sole source
                # of "configured or not" — unchecked always means None,
                # even if a numeric value remains displayed in the
                # (disabled) spinbox, checked always means the spinbox's
                # current value, including 1.0 explicit.
                timestep_shift=(
                    self.timestep_shift_spinbox.value()
                    if self.timestep_shift_checkbox.isChecked()
                    else None
                ),
            )
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer les paramètres d'entraînement dans le projet : {exc}\n"
                "Les valeurs précédentes ont été restaurées."
            )
            # Mission 105: unconditional resync to the just-rolled-back
            # Domain state — update_trainings() would wrongly skip this
            # while _dirty is still True and the active Training hasn't
            # changed, exactly the case _force_refresh_training_parameters()
            # exists to bypass (same precedent as LoRAPage's failure sites).
            self._force_refresh_training_parameters()
            return False

        # Mission 105: the save intent is satisfied here regardless of
        # update()'s own True/False return — its idempotent False (every
        # value already matches the persisted Training) still means
        # nothing is left unsaved from the UI's point of view.
        self._dirty = False

        return True

    def prepare_onetrainer_config(self):
        """
        Mission 097: the mission's one real orchestration action —
        materializes the active training's Dataset and writes a real
        OneTrainer configuration file. Never starts OneTrainer, never
        touches the network or the GPU (see MISSION_097.md section
        7/8) — this method's own body never imports or calls anything
        beyond TrainingManager.prepare_onetrainer_config().

        Mission 105: if the form is dirty, the currently displayed
        values are saved first — save_training_parameters()'s own
        failure already shows its own error dialog and returns False
        (never re-inspect _dirty afterward: a failed save resyncs the
        widgets to the rolled-back Domain state and clears _dirty too,
        same "discard and resync" contract as LoRAPage.save_metadata()),
        which this method treats as "stop here", never calling
        TrainingManager.prepare_onetrainer_config() against a save that
        did not actually happen.
        """

        training_id = self.training_manager.active_training_id

        if training_id is None:
            return

        if self._dirty:
            if not self.save_training_parameters():
                return

        try:
            result = self.training_manager.prepare_onetrainer_config(training_id)
        except (TrainingPreparationError, OneTrainerConfigError) as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible de préparer la configuration OneTrainer : {exc}"
            )
            return

        QMessageBox.information(
            self,
            "Configuration préparée",
            "La configuration OneTrainer a été préparée avec succès :\n\n"
            f"Concept : {result.concept_path}\n"
            f"Configuration : {result.config_path}\n"
            f"Résultat attendu : {result.output_path}\n\n"
            "Aucun entraînement n'a été lancé."
        )

    def is_training_active(self) -> bool:
        """
        Mission 100 section 11 (close guard): the Domain-level source of
        truth — never this Page's own `self._active_runner`, which only
        reflects this particular Page instance's own in-flight Job, not
        the persisted Job state that survives across Page rebuilds
        within the same session.

        Mission 161: scans the exact same Domain-level active states
        TrainingManager.has_active_job() itself checks (left entirely
        unchanged, still the source of truth for every other caller —
        e.g. TrainingManager.delete()'s own guard) rather than
        delegating to it, so that exactly one exemption can be carved
        out here: self._deferred_job_id, a Job whose real process has
        already conclusively finished but whose terminal state could
        not be persisted (see _on_job_finished()). Any other active
        Job — on this Training or any other — still makes this return
        True exactly as before; this exemption serves only the 4
        MainWindow guards below (New/Open/Rename/Close), never a
        decision about whether a new Job can be started (start_training()
        has its own separate, unrelated guard).
        """
        for training in self.training_manager.trainings:
            for job in training.jobs:
                if job.state in TRAINING_JOB_ACTIVE_STATES and job.job_id != self._deferred_job_id:
                    return True
        return False

    def confirm_no_active_training(self, blocked_message: str) -> bool:
        """
        Mission 100 section 11: same True=proceed/False=abandon contract
        as InferencePage.confirm_no_active_generation() (Mission 085) —
        never merged with it, a different Manager/Domain entity entirely.
        """
        if not self.is_training_active():
            return True

        QMessageBox.warning(self, "Entraînement en cours", blocked_message)
        return False

    def start_training(self):
        """
        Mission 100: the mission's real execution entry point — creates
        a TrainingJob (Training-scoped Prepare stays untouched) and
        drives it via a TrainingJobRunner. Revalidates OneTrainer's
        launch preconditions itself (via the runner, section 6) even
        though start_training_button is only enabled when
        _refresh_job_controls() last saw them satisfied — a path valid
        when the UI was drawn may have become invalid by the time this
        runs.

        Pre-M124 correction: guarantees that the parameters visible at
        the moment Start is clicked are the ones actually used by the
        new Job. create_job() itself only ever reads the
        onetrainer_config.json already written by the last successful
        TrainingManager.prepare_onetrainer_config() call — never the
        widgets, never the Training object directly — so a dirty form
        is saved first, and Prepare is now called unconditionally,
        every time, right before create_job(). The former conditional
        (only re-Prepare when a session-local `_config_stale` flag was
        True) tracked "was an edit detected since the parameter widgets
        were last (re)loaded" — a purely in-memory, per-page-instance
        signal that is wiped by any reload of those widgets (switching
        to another Training and back, or an application restart),
        with no relation to whether onetrainer_config.json on disk
        still matched this Training's real, persisted state. A Training
        never explicitly Prepared, or one whose file had gone stale
        across such a reload, could therefore reach create_job() with
        either no file at all (raising a raw, English, internal
        TrainingJobError) or a stale one (silently starting a real job
        with outdated parameters, no error at all). Preparing
        unconditionally removes the dependency on that flag entirely —
        create_job() still checks the file exists (defensive, but no
        longer the only thing standing between a Start click and a
        stale run), never a freshness guarantee by itself anymore.
        Prepare itself is cheap and side-effect-free beyond local
        filesystem I/O (dataset materialization + a JSON write, no
        GPU/network/OneTrainer process — see TrainingManager.
        prepare_onetrainer_config()'s own docstring) and idempotent, so
        calling it every time, even when nothing changed, is safe.
        """
        training_id = self.training_manager.active_training_id

        if (
            training_id is None
            or self._active_runner is not None
            # Mission 161: defense-in-depth, structural rather than
            # purely visual — start_training_button is already disabled
            # by _refresh_job_controls() while a Job's terminal state
            # remains unpersisted, but this guard ensures a programmatic
            # call can never create a second deferred Job, which a bare
            # Optional[str] (rather than a set) could not represent.
            or self._deferred_job_id is not None
        ):
            return

        if self._dirty:
            if not self.save_training_parameters():
                # save_training_parameters()'s own error dialog is
                # already shown — never re-inspect _dirty here (a
                # failed save resyncs the widgets and clears it too,
                # same contract as prepare_onetrainer_config() above) —
                # no Job is created against a save that did not happen.
                return

        try:
            self.training_manager.prepare_onetrainer_config(training_id)
        except (TrainingPreparationError, OneTrainerConfigError) as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible de préparer la configuration OneTrainer avant "
                f"le démarrage : {exc}"
            )
            return

        try:
            job = self.training_manager.create_job(training_id)
        except TrainingJobError as exc:
            QMessageBox.critical(self, "Erreur", f"Impossible de démarrer l'entraînement : {exc}")
            return
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer le démarrage de l'entraînement dans le projet : {exc}\n"
                "L'entraînement n'a pas été démarré."
            )
            return

        self._active_job_id = job.job_id
        self._cancel_in_flight = False
        self.job_log_view.clear()

        job_paths = self.training_manager.job_paths(training_id, job.job_id)
        onetrainer_path = self.application_settings_manager.settings.onetrainer_path

        self._active_runner = TrainingJobRunner(job_paths, onetrainer_path)
        self._active_runner.started.connect(self._on_job_started)
        self._active_runner.log_line.connect(self._on_job_log_line)
        self._active_runner.finished.connect(self._on_job_finished)
        self._active_runner.start()

        self._refresh_job_controls()

    def cancel_training(self):
        if self._active_runner is None:
            return

        self._cancel_in_flight = True
        self._active_runner.cancel()
        self._refresh_job_controls()

    def _on_job_started(self):
        # Mission 100 section 5.2: "running" is only ever set once the
        # OneTrainer subprocess is confirmed started by QProcess itself
        # — never assumed the moment start_training() returns.
        try:
            self.training_manager.update_job_state(self._active_job_id, TRAINING_JOB_STATE_RUNNING)
        except WorkspaceManagerError as exc:
            QMessageBox.warning(
                self,
                "Avertissement",
                f"L'entraînement a bien démarré mais son état n'a pas pu être enregistré "
                f"dans le projet : {exc}"
            )
        self._refresh_job_controls()

    def _on_job_log_line(self, line: str):
        self.job_log_view.appendPlainText(line)

    def _on_job_finished(self, state: str, error_message: str, final_output_path: str):
        """
        Mission 161: state/error_message/final_output_path are exactly
        what TrainingJobRunner's own finished signal decided — its own
        one-shot, idempotent determination of what genuinely happened to
        the real process — and are never altered here, including across
        a retry: every attempt below persists this exact same, already
        final, already certain outcome.

        On a WorkspaceManagerError, the user is offered an explicit
        retry (never automatic — each attempt requires a fresh click) in
        a plain iterative loop, never recursion. Retrying and succeeding
        falls through to the exact historical path below. Declining
        (the "Continuer" button, or closing the dialog via X/Escape,
        which QMessageBox reports identically as clickedButton() is not
        retry_button — verified empirically: QMessageBox does not
        auto-assign a RejectRole button as its own escape button, so
        clickedButton() is None after Escape/X, never continue_button
        itself; branching on "is retry_button" rather than "is
        continue_button" makes every non-Retry outcome behave safely
        and identically) records self._deferred_job_id and returns
        early — deliberately never reaching the success/failure
        QMessageBox below, since nothing was actually resolved. The
        Domain Job is never forced into a terminal state here: it stays
        exactly whatever TrainingManager.update_job_state()'s own
        rollback already restored it to (Mission 100), so
        TrainingManager.has_active_job() keeps returning True — only
        is_training_active()'s own Page-level exemption changes.
        """
        kwargs = {}
        if error_message:
            kwargs["error_message"] = error_message
        if final_output_path:
            kwargs["final_output_path"] = final_output_path

        while True:
            try:
                self.training_manager.update_job_state(self._active_job_id, state, **kwargs)
                break
            except WorkspaceManagerError as exc:
                box = QMessageBox(self)
                box.setWindowTitle("Résultat non enregistré")
                box.setText(
                    f"Le résultat de cet entraînement n'a pas pu être enregistré dans le "
                    f"projet : {exc}\n\n"
                    "Vous pouvez réessayer maintenant, ou continuer à utiliser l'application. "
                    "Si vous continuez, cet entraînement restera non résolu : aucun nouvel "
                    "entraînement ne pourra être démarré tant que cette situation persiste, "
                    "et son état ne sera clarifié que par un nouvel essai réussi ou par une "
                    "prochaine ouverture du projet — sans garantie que l'enregistrement "
                    "réussisse alors."
                )
                retry_button = box.addButton("Réessayer", QMessageBox.AcceptRole)
                box.addButton("Continuer", QMessageBox.RejectRole)
                box.setDefaultButton(retry_button)
                box.exec()

                if box.clickedButton() is retry_button:
                    continue

                self._deferred_job_id = self._active_job_id
                self._active_runner = None
                self._active_job_id = None
                self._cancel_in_flight = False
                self._refresh_job_controls()
                return

        self._active_runner = None
        self._active_job_id = None
        self._cancel_in_flight = False
        self._refresh_job_controls()

        if state == "succeeded":
            QMessageBox.information(
                self,
                "Entraînement terminé",
                f"Entraînement terminé avec succès.\n\nLoRA produit : {final_output_path}"
            )
        elif state == "failed":
            QMessageBox.critical(
                self,
                "Entraînement échoué",
                error_message or "L'entraînement a échoué pour une raison inconnue."
            )

    def refresh_job_controls(self, _payload=None):
        """
        Public entry point for changes that happen outside the Workspace
        and are therefore never announced by a Workspace/Training event: a
        Central LoRA Library entry deleted or renamed (the job rows show the
        imported LoRA's current state) and an ApplicationSettings update (the
        Start button depends on the configured OneTrainer path).

        Recomputes exactly what _refresh_job_controls() recomputes, nothing
        else: the job list and the Start/Cancel/import buttons, always from
        the live Managers and the page's own job state. The payload is
        accepted for EventBus compatibility and deliberately never read: it
        is not a source of truth. Unlike update_trainings(), it does not
        reload the parameter widgets, the name editor or the dataset label,
        so an unsaved parameter or name draft is untouched.
        """
        self._refresh_job_controls()

    def _refresh_job_controls(self):
        """
        Mission 100 section 6 ("UI"): Start is disabled outright when
        OneTrainer is not configured — checked here, not left to a
        failed launch attempt, with an actionable hint. Never a modal
        dialog just because the button is unavailable.
        """
        job_active = self._active_runner is not None
        has_selected_training = self.training_manager.active_training_id is not None
        # Mission 161: True while a Job's terminal state is known but
        # unpersisted (see _on_job_finished()) — kept separate from
        # job_active, which stays tied exclusively to _active_runner:
        # the real process is already conclusively finished, so Cancel
        # must stay disabled (nothing left to cancel), only Start is
        # withheld.
        has_deferred_job = self._deferred_job_id is not None

        try:
            resolve_onetrainer_launch(self.application_settings_manager.settings.onetrainer_path)
            onetrainer_configured = True
        except OneTrainerLaunchError:
            onetrainer_configured = False

        self.start_training_button.setEnabled(
            has_selected_training and not job_active and not has_deferred_job and onetrainer_configured
        )
        self.cancel_training_button.setEnabled(job_active and not self._cancel_in_flight)
        self._refresh_caption_check_controls()

        if job_active:
            self.job_state_label.setText(
                "Annulation en cours…" if self._cancel_in_flight else "Entraînement en cours…"
            )
        elif has_deferred_job:
            self.job_state_label.setText(
                "Résultat d'entraînement non enregistré — nouvel entraînement impossible pour l'instant."
            )
        elif not onetrainer_configured:
            self.job_state_label.setText(
                "Configurez OneTrainer dans Réglages avant de démarrer un entraînement."
            )
        else:
            self.job_state_label.setText("")

        self._refresh_jobs_list()

    def _refresh_jobs_list(self):
        """
        Mission 103: rebuilds the small Jobs list of the currently
        selected Training directly from Training.jobs — recomputed
        fresh on every call, never cached, so a Job's import status
        always reflects the real current state of the Central LoRA
        Library rather than a stale snapshot (MISSION_103.md section
        3.3). Selection is preserved across a rebuild by job_id, same
        convention as update_trainings() above for training_list.
        """
        previous_job_id = None
        current_item = self.jobs_list.currentItem()
        if current_item is not None:
            previous_job_id = current_item.data(Qt.UserRole)

        self.jobs_list.blockSignals(True)
        self.jobs_list.clear()

        training = self.training_manager.active_training

        restored_item = None
        if training is not None:
            for job in training.jobs:
                item = QListWidgetItem(self._describe_job(job))
                item.setData(Qt.UserRole, job.job_id)
                self.jobs_list.addItem(item)
                if job.job_id == previous_job_id:
                    restored_item = item

        if restored_item is not None:
            self.jobs_list.setCurrentItem(restored_item)

        self.jobs_list.blockSignals(False)

        self._refresh_import_button_state()

    def _describe_job(self, job) -> str:
        """
        Mission 103 section 3.3: the four import states, computed fresh
        — never a cached boolean — from the Job's own fields and a
        fresh read of the Central LoRA Library.

        The short job identifier follows the date: the same 8 characters
        the appraisal and disk space windows show. It is left out when the
        stored value is empty or is not text.
        """
        timestamp = (
            datetime.fromtimestamp(job.created_at).strftime("%Y-%m-%d %H:%M")
            if job.created_at
            else "?"
        )
        parts = [timestamp]
        if isinstance(job.job_id, str) and job.job_id:
            parts.append(job.job_id[:8])
        parts.append(str(job.state))
        status = " — ".join(parts)

        if job.state != TRAINING_JOB_STATE_SUCCEEDED:
            return status

        # The appraisal comes before the import state, so the line still
        # ends with that state. Only the quick check (size and date) is
        # done here: the file is never read to build this list.
        file_found = bool(job.final_output_path) and Path(job.final_output_path).is_file()
        check = (
            check_assessment(job, job.final_output_path, check_content=False)
            if file_found else None
        )
        status = f"{status} — " + describe_appraisal(
            job.validation_status,
            job.validation_at,
            check.result if check is not None and check.result != CHECK_MISSING else "",
            check.detail if check is not None else "",
            short=True,
        )

        if not file_found:
            return f"{status} — fichier introuvable"

        if not job.imported_lora_id:
            return f"{status} — importable"

        lora = self.lora_library_manager.get(job.imported_lora_id)
        if lora is not None:
            return f"{status} — importé : {lora.name}"

        return f"{status} — LoRA supprimé, réimport possible"

    def _on_job_selection_changed(self, current, previous):
        self._refresh_import_button_state()

    def _assessable_job(self):
        """
        The single Job (if any) whose final LoRA the user may appraise:
        the selected row, succeeded, with its final file present -- or
        already carrying an appraisal, which can always be withdrawn.
        """
        item = self.jobs_list.currentItem()
        if item is None:
            return None

        training = self.training_manager.active_training
        if training is None:
            return None

        job_id = item.data(Qt.UserRole)
        job = next((j for j in training.jobs if j.job_id == job_id), None)

        if job is None or job.state != TRAINING_JOB_STATE_SUCCEEDED:
            return None

        if job.final_output_path and Path(job.final_output_path).is_file():
            return job
        if normalise_status(job.validation_status) != ASSESSMENT_NONE:
            return job
        return None

    def assess_selected_job(self):
        """
        Opens the appraisal window for the selected job. Whatever its
        outcome, the list is rebuilt from the real data (the selection is
        kept by job id), so the row and the buttons always show what is
        recorded.
        """
        job = self._assessable_job()
        if job is None:
            return

        dialog = LoraAssessmentDialog(
            self.training_manager, self.workspace_manager, job, parent=self
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            self._refresh_jobs_list()

    def _refresh_import_button_state(self):
        self.import_lora_button.setEnabled(self._importable_job() is not None)
        self.assess_lora_button.setEnabled(self._assessable_job() is not None)
        # Mission 109: recomputed from the same real data every time,
        # right alongside the import button — never a value cached at
        # import time, so a LoRA deleted afterwards correctly disables
        # this action again on the next selection/refresh.
        self.use_lora_in_inference_button.setEnabled(
            self._usable_in_inference_job() is not None
        )

    def _importable_job(self):
        """
        Mission 103: the single Job (if any) the currently selected row
        of jobs_list may be imported from — None disables the import
        action entirely. Reused as-is by import_selected_job_to_library()
        so the enable check and the actual action never disagree.
        """
        item = self.jobs_list.currentItem()
        if item is None:
            return None

        training = self.training_manager.active_training
        if training is None:
            return None

        job_id = item.data(Qt.UserRole)
        job = next((j for j in training.jobs if j.job_id == job_id), None)

        if job is None or job.state != TRAINING_JOB_STATE_SUCCEEDED:
            return None

        if not job.final_output_path or not Path(job.final_output_path).is_file():
            return None

        if job.imported_lora_id and self.lora_library_manager.get(job.imported_lora_id) is not None:
            return None

        return job

    def _usable_in_inference_job(self):
        """
        Mission 109: the single Job (if any) the currently selected row
        of jobs_list may be sent to Inference for — symmetric to
        _importable_job() above, but the opposite condition: a real
        imported_lora_id that still resolves to a real Central Library
        LoRA. Always re-read live (job.imported_lora_id then a fresh
        lora_library_manager.get() call) — never a boolean cached from
        the moment of import, so a LoRA deleted afterwards is reflected
        immediately on the next selection/refresh.
        """
        item = self.jobs_list.currentItem()
        if item is None:
            return None

        training = self.training_manager.active_training
        if training is None:
            return None

        job_id = item.data(Qt.UserRole)
        job = next((j for j in training.jobs if j.job_id == job_id), None)

        if job is None or not job.imported_lora_id:
            return None

        if self.lora_library_manager.get(job.imported_lora_id) is None:
            return None

        return job

    def use_selected_lora_in_inference(self):
        """
        Mission 109: emits use_lora_in_inference_requested(lora_id) for
        the Job returned by _usable_in_inference_job() — the same
        guard already used to enable/disable the button, so the click
        handler and the enable check never disagree (same discipline
        as import_selected_job_to_library()/_importable_job()). No
        navigation, no InferencePage/Sidebar reference here — MainWindow
        is the sole mediator, exactly like Prompts → Inference (Mission
        033).
        """
        job = self._usable_in_inference_job()
        if job is None:
            return

        self.use_lora_in_inference_requested.emit(job.imported_lora_id)

    def import_selected_job_to_library(self):
        """
        Mission 103 section 3.5: import_lora() first, then — only if it
        succeeds — set_job_imported_lora_id(). The Library entry created
        by a successful import_lora() is never rolled back if the
        second step fails: it is already real and already usable
        (LORA_LIBRARY_IMPORTED already published), so hiding or
        deleting it would be strictly worse than an honest partial-
        success message.
        """
        job = self._importable_job()
        if job is None:
            return

        training = self.training_manager.active_training
        if training is None:
            return

        # Never trust the stored final_output_path blindly — revalidate
        # right before the real copy, since the file could have been
        # removed since the list was last refreshed.
        if not Path(job.final_output_path).is_file():
            QMessageBox.warning(
                self,
                "Fichier introuvable",
                "Le fichier LoRA produit par cet entraînement est introuvable "
                f"({job.final_output_path}). Import annulé."
            )
            self._refresh_jobs_list()
            return

        name, ok = QInputDialog.getText(
            self,
            "Importer dans la Bibliothèque LoRA centrale",
            "Nom :",
            text=training.name,
        )

        if not ok or not name.strip():
            return

        try:
            library_root = resolve_lora_library_root(
                self.application_settings_manager.settings.lora_library_path
            )
        except LoRALibraryPathError as exc:
            QMessageBox.critical(self, "Erreur", str(exc))
            return

        try:
            lora = self.lora_library_manager.import_lora(
                name.strip(), [job.final_output_path], library_root=library_root,
                trigger_word=training.trigger_word,
            )
        except LoRALibraryError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'importer le LoRA dans la Bibliothèque centrale : {exc}"
            )
            return

        try:
            self.training_manager.set_job_imported_lora_id(job.job_id, lora.lora_id)
        except WorkspaceManagerError as exc:
            QMessageBox.warning(
                self,
                "Import partiel",
                f"Le LoRA « {lora.name} » a bien été importé dans la Bibliothèque "
                "centrale et est déjà utilisable, mais son association avec cet "
                f"entraînement n'a pas pu être enregistrée dans le projet : {exc}\n\n"
                "Cet entraînement réapparaîtra comme non importé — une nouvelle "
                "tentative d'import créera une entrée distincte dans la "
                "Bibliothèque, jamais un doublon fusionné automatiquement."
            )
            self._refresh_jobs_list()
            return

        QMessageBox.information(
            self,
            "Import réussi",
            f"Le LoRA « {lora.name} » a été importé dans la Bibliothèque LoRA centrale."
        )
        self._refresh_jobs_list()
