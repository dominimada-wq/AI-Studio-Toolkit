from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.ui.generation_parameters_text import TITLE as PARAMETERS_TITLE

DEFAULT_WIDTH = 1000
DEFAULT_HEIGHT = 750

UNAVAILABLE_MESSAGE = "Image indisponible : fichier introuvable ou illisible."

PARAMETERS_PANEL_MIN_WIDTH = 260
PARAMETERS_PANEL_MAX_WIDTH = 380
COPY_PARAMETERS_LABEL = "Copier les réglages"
PARAMETERS_COPIED_MESSAGE = "Réglages copiés dans le presse-papiers."


class ImagePreviewDialog(QDialog):
    """
    Mission 015: strictly passive image viewer, shared between
    ImagesPage, DatasetsPage and InferencePage's pending preview.
    Receives only a file_path — never a Domain object, a Manager, or a
    Page reference — so it has no channel to touch Workspace.images,
    persistence, or any generation state; visualizing an image can only
    ever read the file at file_path.

    Mission 189: an optional generation_parameters (a
    GenerationParametersView: already formatted strings, still no Domain
    object) adds a read-only "Paramètres de génération" panel beside the
    image, with a "Copier les réglages" button. Without it -- the
    DatasetsPage and InferencePage callers -- the dialog is built exactly
    as before, with no panel.
    """

    def __init__(self, file_path: str, parent=None, generation_parameters=None):
        super().__init__(parent)

        self.setWindowTitle(Path(file_path).name or file_path)
        # Mission 061: same availableGeometry()-bounded default as
        # MainWindow (Mission 060) — DEFAULT_WIDTH/DEFAULT_HEIGHT stay
        # the preferred size whenever the screen has room for them.
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(DEFAULT_WIDTH, available.width())
            height = min(DEFAULT_HEIGHT, available.height())
        else:
            width, height = DEFAULT_WIDTH, DEFAULT_HEIGHT
        self.resize(width, height)

        self._source_pixmap = QPixmap(file_path)
        if self._source_pixmap.isNull():
            self._source_pixmap = None

        layout = QVBoxLayout(self)

        self.fullscreen_button = QPushButton("Plein écran (F11)")
        self.fullscreen_button.clicked.connect(self._toggle_fullscreen)

        layout.addWidget(self.fullscreen_button)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        # Without an explicit minimum size, QLabel.minimumSizeHint()
        # locks onto whatever pixmap was last set on it via
        # setPixmap() — since _update_scaled_pixmap() keeps setting a
        # freshly scaled pixmap, the label's own floor would silently
        # ratchet up on every resize, making the dialog unable to
        # shrink back below its largest-ever rendered size. An
        # explicit (1, 1) floor decouples the layout's minimum size
        # from the currently displayed pixmap.
        self.image_label.setMinimumSize(1, 1)

        self._generation_parameters = generation_parameters
        self.parameters_panel = None
        self.parameters_text = None
        self.copy_parameters_button = None
        self.copy_status_label = None

        if generation_parameters is None:
            layout.addWidget(self.image_label)
        else:
            content = QHBoxLayout()
            content.addWidget(self.image_label, 1)
            content.addWidget(self._build_parameters_panel(generation_parameters))
            layout.addLayout(content, 1)

        if self._source_pixmap is None:
            self.image_label.setText(UNAVAILABLE_MESSAGE)
        else:
            self._update_scaled_pixmap()

        self._fullscreen_shortcut = QShortcut(QKeySequence("F11"), self)
        self._fullscreen_shortcut.activated.connect(self._toggle_fullscreen)

    def showEvent(self, event):
        super().showEvent(event)
        if self._source_pixmap is not None:
            self._update_scaled_pixmap()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._source_pixmap is not None:
            self._update_scaled_pixmap()

    def _update_scaled_pixmap(self):
        # The original pixmap is loaded once in __init__ and kept in
        # memory — every resize/show rescales that single in-memory
        # copy, the file itself is never re-read.
        size = self.image_label.size()
        if size.width() <= 0 or size.height() <= 0:
            return

        scaled = self._source_pixmap.scaled(
            size,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        self.image_label.setPixmap(scaled)

    def _build_parameters_panel(self, view):
        # Mission 189: the text area scrolls on its own, so long prompts
        # and paths never push the panel's title or its button -- nor the
        # dialog's own fullscreen button -- out of view.
        panel = QWidget()
        panel.setMinimumWidth(PARAMETERS_PANEL_MIN_WIDTH)
        panel.setMaximumWidth(PARAMETERS_PANEL_MAX_WIDTH)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)

        title = QLabel(PARAMETERS_TITLE)
        title.setStyleSheet("font-weight:bold;")
        panel_layout.addWidget(title)

        lines = [f"{label} : {value}" for label, value in view.rows]
        if view.notice:
            lines.append(view.notice)
        self.parameters_text = QPlainTextEdit()
        self.parameters_text.setReadOnly(True)
        self.parameters_text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.parameters_text.setPlainText("\n".join(lines))
        panel_layout.addWidget(self.parameters_text, 1)

        self.copy_parameters_button = QPushButton(COPY_PARAMETERS_LABEL)
        self.copy_parameters_button.setEnabled(view.has_parameters)
        self.copy_parameters_button.clicked.connect(self._copy_parameters)
        panel_layout.addWidget(self.copy_parameters_button)

        self.copy_status_label = QLabel("")
        panel_layout.addWidget(self.copy_status_label)

        self.parameters_panel = panel
        return panel

    def _copy_parameters(self):
        QApplication.clipboard().setText(self._generation_parameters.as_text())
        self.copy_status_label.setText(PARAMETERS_COPIED_MESSAGE)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
