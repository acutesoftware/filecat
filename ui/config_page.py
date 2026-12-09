import json
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox, QPlainTextEdit

from filecat.configuration import export_to, import_snapshot, preview_import
from filecat.locations import read_config
from filecat.processing import processing_lock
from .widgets import Page, actions


class Configuration(Page):
    def __init__(self, context):
        super().__init__(context)
        self.layout.addWidget(QLabel('SQLite holds the live configuration. Preview an import before applying it.',
                                     wordWrap=True))
        self.report = QPlainTextEdit(readOnly=True)
        self.layout.addWidget(self.report)
        buttons = actions(self.layout, Export_configuration=self.export, Import_configuration=self.preview,
                          Apply_import=self.apply)
        self.apply_button = buttons['Apply_import']
        self.apply_button.setEnabled(False)
        self.pending = None
        context.commands.succeeded.connect(self.completed)
        context.commands.busy.connect(lambda active: self.apply_button.setEnabled(not active and self.pending is not None))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Export configuration to a new file',
                                             str(self.context.folder/'filecat-export.json'), 'JSON (*.json)')
        if path:
            self.task(lambda db, *_: export_to(db, Path(path)), label='Export configuration')

    def preview(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Preview configuration import',
                                             str(self.context.folder), 'JSON (*.json)')
        if not path:
            return
        self.pending = None
        self.apply_button.setEnabled(False)
        self.report.clear()
        def command(db, *_):
            snapshot = read_config(Path(path))
            preview = preview_import(db, Path(path), snapshot)
            return {'configuration_preview': preview, 'snapshot': snapshot, 'path': Path(path)}
        self.task(command, label='Preview configuration import')

    def completed(self, result):
        if not isinstance(result, dict):
            return
        if 'configuration_preview' in result:
            preview = result['configuration_preview']
            self.pending = (result['path'], result['snapshot'], preview['baseline'])
            changes = preview['changes']
            lines = []
            for change in changes:
                lines.append(f"{change['action'].title()} {change['section']} · {change['name']}")
                if 'before' in change:
                    lines.extend(f"  {key.title()}: {json.dumps(change[key], ensure_ascii=False)}"
                                 for key in ('before','after') if change[key] is not None)
            self.report.setPlainText('\n'.join(lines) or 'No configuration changes.')
        elif 'configuration_applied' in result:
            self.report.appendPlainText('Configuration applied.')

    def apply(self):
        if self.pending is None:
            return
        if QMessageBox.question(self, 'Apply configuration import',
                                'Apply the previewed changes to this catalogue?') != QMessageBox.StandardButton.Yes:
            return
        path, snapshot, baseline = self.pending
        self.pending = None
        self.apply_button.setEnabled(False)
        def command(db, *_):
            with processing_lock(self.context.work_folder):
                return {'configuration_applied': import_snapshot(db,path,snapshot,baseline)}
        self.task(command, label='Apply configuration import')

