from collections import Counter
from pathlib import Path

from PySide6.QtCore import Qt, QSize, QItemSelectionModel, QUrl
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QComboBox,
    QLabel,
    QMenu,
    QPushButton,
    QListWidget,
    QListWidgetItem,
    QDialog,
    QFileDialog,
    QMessageBox,
)

from src.engines.reference_image import ReferenceImageError, read_oriented_size
from src.infrastructure import external_open
from src.managers.workspace_manager import RemovalInspectionError, WorkspaceManagerError
from src.ui.dialogs.image_preview_dialog import ImagePreviewDialog
from src.ui.generation_parameters_text import build_generation_parameters
from src.ui.dialogs.import_collision_dialog import ImportCollisionDialog
from src.ui.thumbnails import load_thumbnail_icon, file_mtime_sort_key

THUMBNAIL_SIZE = QSize(128, 128)
GRID_SIZE = QSize(150, 170)

# Mission 169: a blocking message lists at most this many LoRA references
# (the count in its header stays exact).
MAX_LISTED_LORA_REFERENCES = 5


class ImagesPage(QWidget):

    def __init__(self, workspace_manager):
        super().__init__()

        self.workspace_manager = workspace_manager

        layout = QVBoxLayout(self)

        title = QLabel("Images")
        title.setStyleSheet("""
            QLabel{
                font-size:24px;
                font-weight:bold;
            }
        """)

        layout.addWidget(title)

        self.import_button = QPushButton("Importer des images")
        self.import_button.clicked.connect(self.import_images)

        layout.addWidget(self.import_button)

        sort_row = QHBoxLayout()

        sort_label = QLabel("Trier par :")

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Nom (A → Z)", "name")
        self.sort_combo.addItem("Date du fichier (plus récent d'abord)", "date")
        self.sort_combo.addItem("Ordre d'ajout (derniers ajouts d'abord)", "added")
        self.sort_combo.setItemData(
            self.sort_combo.count() - 1,
            "Affiche les images dans l'ordre inverse de la liste enregistrée, "
            "sans utiliser la date des fichiers.",
            Qt.ToolTipRole,
        )
        # The default criterion is selected before the signal is connected:
        # connecting first would rebuild the list from __init__, before the
        # list widget below exists.
        self.sort_combo.setCurrentIndex(self.sort_combo.count() - 1)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_criterion_changed)

        sort_row.addWidget(sort_label)
        sort_row.addWidget(self.sort_combo)

        layout.addLayout(sort_row)

        self.list_widget = QListWidget()
        self.list_widget.setViewMode(QListWidget.IconMode)
        self.list_widget.setResizeMode(QListWidget.Adjust)
        self.list_widget.setMovement(QListWidget.Static)
        self.list_widget.setWordWrap(True)
        self.list_widget.setIconSize(THUMBNAIL_SIZE)
        self.list_widget.setGridSize(GRID_SIZE)
        # Mission 046: ExtendedSelection lets "Supprimer" act on several
        # images at once — enlarge_button/double-click keep operating
        # on currentItem() alone (Qt's own notion of the focused item),
        # unchanged single-image preview semantics.
        self.list_widget.setSelectionMode(QListWidget.ExtendedSelection)
        self.list_widget.itemSelectionChanged.connect(self._update_enlarge_button_state)
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        # Mission 188 (EF-02): right-click menu acting on the image under
        # the cursor -- see _on_context_menu_requested().
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._on_context_menu_requested)

        layout.addWidget(self.list_widget)

        action_buttons = QHBoxLayout()

        self.enlarge_button = QPushButton("Voir en grand")
        self.enlarge_button.setEnabled(False)
        self.enlarge_button.clicked.connect(self._on_enlarge_clicked)

        self.delete_button = QPushButton("Supprimer")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected_images)

        action_buttons.addWidget(self.enlarge_button)
        action_buttons.addWidget(self.delete_button)

        layout.addLayout(action_buttons)

    def import_images(self):

        if not self.workspace_manager.opened:
            QMessageBox.warning(
                self,
                "Aucun projet ouvert",
                "Ouvrez ou créez un projet avant d'importer des images."
            )
            return

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Sélectionner des images",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )

        if not files:
            return

        # Mission 028 (second smoke test): a colliding name is never
        # auto-suffixed without asking anymore — preview first, and if
        # anything collides, resolve every collision in a single
        # dialog (never one QMessageBox per file) before the real
        # import runs. WorkspaceStorage.copy_into_workspace()'s own
        # silent auto-suffix remains the underlying safety net for any
        # caller that skips this dialog (tests, programmatic use) —
        # only this UI-driven flow now always asks first.
        collisions = self.workspace_manager.preview_collisions(files)
        ui_skipped = []
        renames = {}

        if collisions:
            dialog = ImportCollisionDialog(collisions, parent=self)
            if dialog.exec() != QDialog.Accepted:
                return

            for source, choice in dialog.decisions().items():
                if choice is None:
                    ui_skipped.append(source)
                else:
                    renames[source] = choice

            files = [f for f in files if f not in ui_skipped]

        # Mission 067: add_images() now rollbacks Workspace.images and
        # compensates any newly created copy before re-raising on a
        # save() failure — nothing here needs to reintroduce the
        # imported files, a retry with the same selection is a genuine
        # new attempt.
        try:
            result = self.workspace_manager.add_images(files, renames=renames)
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer l'import dans le projet : {exc}\n"
                "Aucune image n'a été importée."
            )
            return

        self._show_import_result(result, ui_skipped=ui_skipped)

    def _show_import_result(self, result, ui_skipped=None):

        all_skipped = list(ui_skipped or []) + list(result.skipped)

        if result.failed:
            failed_names = ", ".join(Path(p).name for p in result.failed)
            message = f"{result.added} image(s) importée(s)."
            if all_skipped:
                message += f" {len(all_skipped)} ignorée(s) ou déjà présente(s)."
            message += f" {len(result.failed)} échec(s) : {failed_names}."
            QMessageBox.warning(self, "Import partiellement réussi", message)
        elif result.added == 0:
            QMessageBox.information(
                self,
                "Import terminé",
                "Aucune nouvelle image importée (ignorée(s) ou déjà présente(s))."
            )
        elif all_skipped:
            QMessageBox.information(
                self,
                "Import terminé",
                f"{result.added} image(s) importée(s), "
                f"{len(all_skipped)} ignorée(s) ou déjà présente(s)."
            )
        else:
            QMessageBox.information(
                self,
                "Import terminé",
                f"{result.added} image(s) importée(s)."
            )

    def _on_sort_criterion_changed(self):

        workspace = self.workspace_manager.current_workspace
        self.update_images(workspace.to_dict() if workspace is not None else None)

    def update_images(self, workspace):

        # Mission 082: preserve selectedItems()/currentItem() across a
        # rebuild triggered by an event unrelated to this gallery's own
        # content (e.g. WORKSPACE_SAVED from an unrelated Settings/
        # Character save) — file_path (Qt.UserRole) is a stable identity
        # since each Workspace copies its images under its own root, so
        # no cross-Workspace collision is structurally possible (unlike
        # DatasetsPage.images_list/LoRAPage.files_list, see their own
        # comments) — no extra guard is needed here.
        previously_selected_paths = {
            item.data(Qt.UserRole) for item in self.list_widget.selectedItems()
        }
        current_item = self.list_widget.currentItem()
        previously_current_path = current_item.data(Qt.UserRole) if current_item is not None else None

        self.list_widget.blockSignals(True)
        self.list_widget.clear()

        if workspace is not None:
            if self.sort_combo.currentData() == "date":
                sorted_images = sorted(
                    workspace.get("images", []),
                    key=lambda image: file_mtime_sort_key(image["file_path"]),
                    reverse=True,
                )
            elif self.sort_combo.currentData() == "added":
                # Presentation only: a reversed copy of the recorded list
                # (last recorded entry first), not a date.
                sorted_images = list(reversed(workspace.get("images", [])))
            else:
                sorted_images = sorted(
                    workspace.get("images", []),
                    key=lambda image: Path(image["file_path"]).name.lower(),
                )
            for image in sorted_images:
                self.list_widget.addItem(self._build_item(image["file_path"]))

        restored_current_item = None
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            file_path = item.data(Qt.UserRole)
            if file_path in previously_selected_paths:
                item.setSelected(True)
            if file_path == previously_current_path:
                restored_current_item = item

        if restored_current_item is not None:
            # NoUpdate: setCurrentItem()'s default selection command would
            # otherwise disturb the selectedItems() just restored above —
            # see MISSION_082.md for the empirical proof.
            self.list_widget.setCurrentItem(restored_current_item, QItemSelectionModel.NoUpdate)

        self.list_widget.blockSignals(False)
        self._update_enlarge_button_state()

    def _build_item(self, file_path):
        item = QListWidgetItem()
        item.setIcon(self._load_thumbnail_icon(file_path))
        item.setText(Path(file_path).name)
        item.setToolTip(file_path)
        item.setData(Qt.UserRole, file_path)
        return item

    def _load_thumbnail_icon(self, file_path):
        return load_thumbnail_icon(file_path, THUMBNAIL_SIZE, self.style())

    def _update_enlarge_button_state(self):
        self.enlarge_button.setEnabled(self.list_widget.currentItem() is not None)
        # Mission 046: "Supprimer" follows the same has-a-selection
        # state as "Voir en grand" — no second source of truth for
        # image-selection gating in this Page.
        self.delete_button.setEnabled(bool(self.list_widget.selectedItems()))

    def _on_item_double_clicked(self, item):
        self._open_preview(item.data(Qt.UserRole))

    def _on_enlarge_clicked(self):
        item = self.list_widget.currentItem()
        if item is None:
            return
        self._open_preview(item.data(Qt.UserRole))

    def _open_preview(self, file_path):
        ImagePreviewDialog(
            file_path,
            parent=self,
            generation_parameters=self._generation_parameters(file_path),
        ).exec()

    def _generation_parameters(self, file_path):
        """
        Mission 189: the readable generation parameters of this gallery
        image -- the recorded metadata (None for an imported image) and
        the size read from the file itself (None when it is missing or
        unreadable; the recorded size never stands in for it). Read only:
        nothing is written, nothing is corrected.
        """
        metadata = None
        workspace = self.workspace_manager.current_workspace
        if workspace is not None:
            for image in workspace.images:
                if image.file_path == file_path:
                    metadata = image.generation_metadata
                    break
        try:
            file_size = read_oriented_size(file_path)
        except ReferenceImageError:
            file_size = None
        return build_generation_parameters(Path(file_path).name, file_size, metadata)

    # Mission 188 (EF-02): hand an image to another program. The menu acts
    # on the image under the cursor only, whatever else is selected. None
    # of these actions writes to the project or uploads anything; a
    # program the image is opened with may itself save changes to it.

    def _on_context_menu_requested(self, pos):
        item = self.list_widget.itemAt(pos)
        if item is None:
            return
        menu = self._build_context_menu(item.data(Qt.UserRole))
        menu.exec(self.list_widget.viewport().mapToGlobal(pos))

    def _build_context_menu(self, file_path):
        menu = QMenu(self)
        if external_open.is_supported():
            menu.addAction("Ouvrir avec…").triggered.connect(
                lambda _checked=False: self._open_with(file_path)
            )
        menu.addAction("Ouvrir avec l'application par défaut").triggered.connect(
            lambda _checked=False: self._open_with_default_application(file_path)
        )
        menu.addAction("Copier l'image").triggered.connect(
            lambda _checked=False: self._copy_image(file_path)
        )
        if external_open.is_supported():
            menu.addAction("Afficher dans l'Explorateur").triggered.connect(
                lambda _checked=False: self._reveal_in_explorer(file_path)
            )
        return menu

    def _image_file_exists(self, file_path):
        if Path(file_path).is_file():
            return True
        QMessageBox.warning(
            self,
            "Image introuvable",
            f"Le fichier de cette image est introuvable :\n{file_path}",
        )
        return False

    def _open_with(self, file_path):
        if not self._image_file_exists(file_path):
            return
        try:
            external_open.show_open_with_dialog(file_path, int(self.window().winId()))
        except external_open.ExternalOpenError as exc:
            QMessageBox.warning(self, "Ouvrir avec…", str(exc))

    def _open_with_default_application(self, file_path):
        if not self._image_file_exists(file_path):
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(file_path)):
            QMessageBox.warning(
                self,
                "Ouvrir avec l'application par défaut",
                f"Aucune application n'a pu ouvrir cette image :\n{file_path}",
            )

    def _copy_image(self, file_path):
        if not self._image_file_exists(file_path):
            return
        image = QImage(file_path)
        if image.isNull():
            QMessageBox.warning(
                self,
                "Copier l'image",
                f"Cette image ne peut pas être lue, rien n'a été copié :\n{file_path}",
            )
            return
        # The image content itself, not its path: it can be pasted into
        # any program that accepts a pasted image.
        QApplication.clipboard().setImage(image)

    def _reveal_in_explorer(self, file_path):
        if not self._image_file_exists(file_path):
            return
        try:
            external_open.reveal_in_explorer(file_path)
        except external_open.ExternalOpenError as exc:
            QMessageBox.warning(self, "Afficher dans l'Explorateur", str(exc))

    def delete_selected_images(self):

        paths = [item.data(Qt.UserRole) for item in self.list_widget.selectedItems()]

        if not paths:
            return

        blocked_by = self.workspace_manager.images_referenced_by_datasets(paths)

        # Mission 169: advisory pre-check only — remove_images() recomputes
        # every protection itself when it is actually called. An inspection
        # failure never replaces a Dataset refusal that is already known.
        try:
            blocked_loras = self.workspace_manager.lora_thumbnails_blocking_removal(paths)
        except RemovalInspectionError as exc:
            if not blocked_by:
                self._show_inspection_error(exc)
                return
            blocked_loras = []

        if blocked_by or blocked_loras:
            QMessageBox.warning(
                self,
                "Suppression impossible",
                self._blocked_removal_message(blocked_by, blocked_loras),
            )
            return

        preview = self.workspace_manager.preview_image_removal(paths)

        if preview.reference_only and not preview.deletable:
            title = "Retirer les images sélectionnées ?"
            text = (
                "Ces images seront retirées de la galerie du projet. "
                "Aucun fichier ne sera supprimé du disque."
            )
            accept_label = "Retirer"
        elif preview.deletable and not preview.reference_only:
            title = "Supprimer les images sélectionnées ?"
            text = (
                "Les images seront retirées de la galerie et les fichiers correspondants "
                "seront supprimés définitivement du projet. Cette action est irréversible."
            )
            accept_label = "Supprimer"
        else:
            title = "Supprimer les images sélectionnées ?"
            text = (
                f"{len(preview.deletable)} image(s) seront retirées de la galerie et "
                "leur(s) fichier(s) seront supprimé(s) définitivement du projet. "
                f"{len(preview.reference_only)} image(s) seront retirées de la galerie "
                "sans suppression de fichier."
            )
            accept_label = "Continuer"

        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        accept_button = box.addButton(accept_label, QMessageBox.AcceptRole)
        cancel_button = box.addButton("Annuler", QMessageBox.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()

        if box.clickedButton() is not accept_button:
            return

        # Mission 066: remove_images() is persistence-first — a
        # WorkspaceManagerError here means the removal was never
        # persisted and no file was touched (see its docstring); a
        # successful return already reflects a durable, project-level
        # removal even if deletion_failed is non-empty below, so it
        # must never be presented as a failure of the removal itself.
        try:
            result = self.workspace_manager.remove_images(paths)
        except RemovalInspectionError as exc:
            # Before the generic handler (it is a WorkspaceManagerError):
            # an inspection failure is not a failed save.
            self._show_inspection_error(exc)
            return
        except WorkspaceManagerError as exc:
            QMessageBox.critical(
                self,
                "Erreur",
                f"Impossible d'enregistrer la suppression dans le projet : {exc}\n"
                "Aucun fichier n'a été supprimé."
            )
            return

        # Mission 169: the Manager recomputed its protections at call time —
        # a reference may have appeared while the confirmation dialog's own
        # event loop was running. Nothing was saved or deleted in that case.
        if result.blocked:
            QMessageBox.warning(
                self,
                "Suppression impossible",
                self._blocked_removal_message(result.blocked_by, result.blocked_by_loras),
            )
            return

        if result.deletion_failed:
            names = ", ".join(Path(p).name for p in result.deletion_failed)
            QMessageBox.warning(
                self,
                "Suppression partielle",
                "Les images ont été retirées du projet. Suppression sur disque "
                f"impossible pour {len(result.deletion_failed)} fichier(s) : {names}."
            )

    def _show_inspection_error(self, exc):
        QMessageBox.critical(
            self,
            "Erreur",
            f"Impossible de vérifier les miniatures LoRA avant la suppression : {exc}\n"
            "Aucune image n'a été supprimée."
        )

    def _blocked_removal_message(self, blocked_by, blocked_loras):
        paragraphs = []

        if blocked_by:
            dataset_names = ", ".join(sorted(blocked_by.keys()))
            paragraphs.append(
                "Une ou plusieurs images sélectionnées sont encore utilisées par un ou "
                f"plusieurs Datasets ({dataset_names}). Retirez-les d'abord de ces "
                "Datasets avant de les supprimer de la galerie Images."
            )

        if blocked_loras:
            paragraphs.append(self._blocked_loras_paragraph(blocked_loras))

        # One single message, even for a combined blocking.
        return "\n\n".join(paragraphs)

    def _blocked_loras_paragraph(self, references):
        labels = [
            (reference.character_name or "(sans nom)", reference.lora_name or "(sans nom)")
            for reference in references
        ]
        occurrences = Counter(labels)

        lines = []
        for reference, (character_name, lora_name) in zip(references, labels):
            line = f"• « {lora_name} » (personnage « {character_name} »)"
            if occurrences[(character_name, lora_name)] > 1:
                # A reading aid only, not a uniqueness guarantee: the
                # references themselves are identified by (character_id,
                # lora_id).
                line += f" [id {reference.lora_id[:8]}]"
            lines.append(line)

        listed = lines[:MAX_LISTED_LORA_REFERENCES]
        hidden = len(lines) - len(listed)
        if hidden:
            listed.append(f"• … et {hidden} autre(s) LoRA")

        return (
            "Une ou plusieurs images sélectionnées sont encore utilisées comme miniature "
            f"de LoRA ({len(references)} au total) :\n"
            + "\n".join(listed)
            + "\nChoisissez d'abord une autre miniature pour chacune de ces LoRA avant de "
            "supprimer ces images de la galerie Images."
        )
