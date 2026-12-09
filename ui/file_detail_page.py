import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QInputDialog, QLabel, QPlainTextEdit, QProgressBar, QScrollArea, QSplitter,
                               QToolBox, QVBoxLayout, QWidget)

from filecat.__main__ import edit_tag
from filecat.desktop import settings
from filecat.images import image_sizes
from filecat.time_display import display_time, modified_time
from .widgets import Page, actions, open_path, show_json
from .workers import PreviewLoader


def choose_provider(parent, context):
    rows = context.query('SELECT provider_id,name,profile_json FROM llm_provider WHERE enabled ORDER BY name')
    choices = {f"{r['name']} ({'local' if json.loads(r['profile_json'])['backend']=='ollama' else 'cloud'})":
               r['provider_id'] for r in rows}
    if choices:
        value, ok = QInputDialog.getItem(parent, 'Run with provider', 'Provider', list(choices), editable=False)
        if ok:
            return choices[value]


class FileDetail(Page):
    step = Signal(int)
    back = Signal()

    def __init__(self, context):
        super().__init__(context)
        self.file_id = None
        self.path = ''
        self.rerun_started = None
        self.rerun_file = None
        self.rerun_name = ''
        self.rerun_current = ''
        self.rerun_result = ''
        self.rerun_warning = ''
        self.rerun_buttons = []
        self.rerun_file_present = False
        self.preview_request = 0
        self.preview_pool = QThreadPool(self)
        self.preview_pool.setMaxThreadCount(2)
        actions(self.layout, Back=self.back.emit, Previous=lambda: self.step.emit(-1),
                Next=lambda: self.step.emit(1), Open_Original=lambda: open_path(self.path),
                Open_Containing_Folder=lambda: open_path(self.path, True))
        file_actions = actions(self.layout, Rerun_All_Classifiers=self.rerun_all,
                               Retry_image_preview=self.retry_preview)
        self.rerun_all_button = file_actions['Rerun_All_Classifiers']
        self.rerun_all_button.setEnabled(False)
        self.retry_preview_button = file_actions['Retry_image_preview']
        self.retry_preview_button.hide()
        self.rerun_all_button.setToolTip('Rerun tags, description and other eligible classifiers for this file.')
        self.rerun_status = QLabel(wordWrap=True)
        self.rerun_status.setTextFormat(Qt.TextFormat.PlainText)
        self.rerun_status.hide()
        self.layout.addWidget(self.rerun_status)
        self.rerun_progress = QProgressBar()
        self.rerun_progress.setRange(0, 0)
        self.rerun_progress.hide()
        self.layout.addWidget(self.rerun_progress)
        self.rerun_timer = QTimer(self, interval=1000)
        self.rerun_timer.timeout.connect(self.update_rerun_status)
        context.commands.busy.connect(self.rerun_busy)
        context.commands.progress.connect(self.rerun_event)
        context.commands.succeeded.connect(self.rerun_finished)
        context.commands.failed.connect(self.rerun_failed)
        self.splitter = QSplitter()
        self.layout.addWidget(self.splitter)
        self.preview = QScrollArea(widgetResizable=True)
        self.splitter.addWidget(self.preview)
        details = QScrollArea(widgetResizable=True)
        self.splitter.addWidget(details)
        content = QWidget()
        details.setWidget(content)
        layout = QVBoxLayout(content)
        self.meta = QLabel(wordWrap=True)
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        self.meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.meta)
        self.tags = QLabel(wordWrap=True)
        self.tags.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.tags)
        actions(layout, Add_Manual_Tag=lambda: self.tag('add'), Remove_Manual_Tag=lambda: self.tag('clear'),
                Exclude_Tag=lambda: self.tag('exclude'), Restore_Tag=lambda: self.tag('clear', True))
        self.panels = QToolBox()
        layout.addWidget(self.panels, 1)

    def tag(self, action, restore=False):
        if action == 'clear':
            rows = self.context.query('''SELECT display_name FROM file_tag JOIN tag USING(tag_id)
                WHERE file_id=? AND source='manual' AND state=?''',
                                      (self.file_id, 'excluded' if restore else 'present'))
            if not rows:
                return
            name, ok = QInputDialog.getItem(self, 'Manual tag', 'Tag', [r['display_name'] for r in rows], editable=False)
        else:
            name, ok = QInputDialog.getText(self, 'Manual tag', 'Canonical tag or alias')
        if ok:
            path = self.path
            label = 'Restore tag' if restore else {'add': 'Add manual tag', 'clear': 'Remove manual tag',
                                                   'exclude': 'Exclude tag'}[action]
            self.task(lambda db, *_: edit_tag(db, action, path, name), label=f'{label} {name}')

    def rerun_all(self):
        if self.rerun_file_present:
            self.rerun(None, 'all classifiers for this file')

    def retry_preview(self):
        if self.file_id is not None:
            self.task(self.context.operation('previews', {'file': self.file_id, 'retry_failed': True}),
                      label='Retry image preview')

    def rerun(self, classifier, name, explicit=False):
        if self.file_id is None or self.context.commands.worker:
            return
        provider = choose_provider(self, self.context) if explicit else None
        if explicit and provider is None:
            return
        operation = self.context.operation('classifier', {'file': self.file_id, 'classifier': classifier,
                                                          'provider': provider})
        self.rerun_file = self.file_id
        self.rerun_name = name
        self.rerun_current = self.rerun_warning = self.rerun_result = ''
        self.rerun_started = monotonic()
        if self.context.submit(operation, label=f'Rerun {name}'):
            self.rerun_timer.start()
        else:
            self.rerun_started = None
            self.rerun_result = 'Another FileCat operation is running.'
        self.update_rerun_status()

    def update_rerun_status(self):
        matches_file = self.file_id == self.rerun_file
        active = self.rerun_started is not None
        self.rerun_progress.setVisible(active and matches_file)
        self.rerun_status.setVisible(matches_file and (active or bool(self.rerun_result)))
        if active:
            elapsed = int(monotonic() - self.rerun_started)
            current = f' · {self.rerun_current}' if self.rerun_current != self.rerun_name and self.rerun_current else ''
            self.rerun_status.setText(f'Running {self.rerun_name}{current} · {elapsed} s elapsed. You can keep browsing.')
        elif matches_file:
            self.rerun_status.setText(self.rerun_result)

    def rerun_busy(self, active):
        self.rerun_all_button.setEnabled(self.rerun_file_present and not active)
        self.retry_preview_button.setEnabled(not active)
        for button in self.rerun_buttons:
            button.setDisabled(active)
        if not active and self.rerun_started is not None:
            self.rerun_started = None
            self.rerun_timer.stop()
        self.update_rerun_status()

    def rerun_event(self, event):
        if self.rerun_started is None:
            return
        if event['type'] == 'warning':
            self.rerun_warning = event['message']
        elif event['type'] == 'file_started':
            self.rerun_current = event['classifier']
            self.update_rerun_status()

    def rerun_finished(self, result):
        if self.rerun_started is None or not isinstance(result, dict):
            return
        saved, failed = result['outputs_saved'], result['failures']
        if saved and (failed or result['stop_reason'] != 'no_work'):
            reason = result['stop_reason'].replace('_', ' ')
            details = f'{saved} saved, {failed} failed.'
            message = details if reason == 'no work' else f'{reason.capitalize()}. {details}'
        elif saved == 1:
            message = 'Updated result saved.'
        elif saved:
            message = f'{saved} updated results saved.'
        elif failed:
            message = self.rerun_warning or 'Failed. See Logs for details.'
        elif result['stop_reason'] in ('cancelled', 'time_limit'):
            message = 'Stopped before saving a result.'
        else:
            message = 'No eligible work was found.'
        self.rerun_result = f'{self.rerun_name} · {message}'

    def rerun_failed(self, message):
        if self.rerun_started is not None:
            self.rerun_result = f'{self.rerun_name} · {message}'

    def refresh(self):
        self.update_rerun_status()
        self.rerun_file_present = False
        self.rerun_all_button.setEnabled(False)
        if self.file_id is None:
            return
        rows = self.context.query('''SELECT file_id,path,file_type,size_bytes,is_present,modified_at,
                                     file_revision,llm_tags_done,llm_preview_path,llm_preview_revision,
                                     llm_preview_width,llm_preview_height,preview_error,preview_error_revision,
                                     CASE WHEN thumbnail_revision=file_revision THEN thumbnail END AS thumbnail,
                                     (SELECT count(*) FROM pending_classifier p WHERE p.file_id=f.file_id) AS pending
                                     FROM file f WHERE file_id=?''', (self.file_id,))
        if not rows:
            return
        row = rows[0]
        self.rerun_file_present = bool(row['is_present'])
        self.rerun_all_button.setEnabled(self.rerun_file_present and self.context.commands.worker is None)
        self.retry_preview_button.setVisible(self.rerun_file_present and row['file_type']=='image')
        previous = self.panels.currentWidget()
        selected_classifier = previous.property('classifier_id') if previous and self.path == row['path'] else None
        self.path = row['path']
        meta = dict(row, modified_at=modified_time(row['modified_at']).strftime('%Y-%m-%d %H:%M:%S %Z'))
        tags_done = meta.pop('llm_tags_done')
        pending = meta.pop('pending')
        for key in ('llm_preview_path','llm_preview_revision','llm_preview_width','llm_preview_height',
                    'thumbnail','preview_error','preview_error_revision'):
            meta.pop(key)
        if row['preview_error_revision'] == row['file_revision']:
            meta['preview_issue'] = row['preview_error']
        meta['initial_tags'] = 'Complete' if tags_done == 'Y' else 'Pending'
        meta['pending_classifiers'] = pending
        self.meta.setText('\n'.join(f'{k.replace("_"," ").title()}  {v}' for k,v in meta.items()))
        self.load_preview(row)
        tags = self.context.query("""SELECT display_name, source, state FROM file_tag ft JOIN tag USING(tag_id)
            JOIN file USING(file_id) WHERE ft.file_id=? AND (source='manual' OR (llm_tags_done='Y' AND is_present))
            ORDER BY display_name""", (self.file_id,))
        self.tags.setText('\n'.join(f"{label}  " + (', '.join(t['display_name'] for t in tags
            if (t['source'],t['state']) == key) or '—') for label,key in (
                ('Automatic current', ('llm','present')), ('Manual additions', ('manual','present')),
                ('Manual exclusions', ('manual','excluded')))))
        self.rerun_buttons.clear()
        while self.panels.count():
            widget = self.panels.widget(0)
            self.panels.removeItem(0)
            widget.deleteLater()
        classifiers = self.context.query('''SELECT c.classifier_id,c.name,v.version_no,o.output_json,o.backend,
            o.model,o.completed_at,old.version_no AS result_version,
            CASE WHEN i.issue_type IS NOT NULL THEN i.issue_type
                 WHEN e.file_id IS NULL THEN 'ineligible'
                 WHEN current.file_id IS NOT NULL THEN 'current'
                 WHEN o.file_id IS NOT NULL THEN 'outdated' ELSE 'pending' END AS state
            FROM classifier c LEFT JOIN classifier_version v ON v.classifier_version_id=c.current_version_id
            LEFT JOIN file_classifier_output o ON o.file_id=? AND o.classifier_id=c.classifier_id
            LEFT JOIN classifier_version old ON old.classifier_version_id=o.classifier_version_id
            LEFT JOIN eligible_classifier e ON e.file_id=? AND e.classifier_id=c.classifier_id
            LEFT JOIN current_classifier_output current ON current.file_id=? AND current.classifier_id=c.classifier_id
            LEFT JOIN current_issue i ON i.issue_id=(SELECT max(issue_id) FROM current_issue
                WHERE file_id=? AND classifier_id=c.classifier_id)
            WHERE EXISTS(SELECT 1 FROM file_type_classifier m WHERE m.classifier_id=c.classifier_id
                         AND m.file_type IN (?, '*')) ORDER BY c.name''', (self.file_id,)*4+(row['file_type'],))
        for item in classifiers:
            panel = QWidget()
            layout = QVBoxLayout(panel)
            classifier = item['classifier_id']
            name = item['name']
            panel.setProperty('classifier_id', classifier)
            requirements = self.context.query('''SELECT display_name, EXISTS(SELECT 1 FROM effective_file_tag e
                WHERE e.file_id=? AND e.tag_id=t.tag_id) AS met FROM classifier_required_tag
                JOIN tag t USING(tag_id) WHERE classifier_id=?''', (self.file_id, classifier))
            text_gate = '\nRequires current HAS_TEXT = Y' if name == 'gettext' else ''
            layout.addWidget(QLabel(f"Active version {item['version_no']}  ·  Result version {item['result_version']}\n"
                                    f"{item['backend'] or '—'} / {item['model'] or '—'}  {display_time(item['completed_at'])}\n"
                                    + 'Required tags  ' + ', '.join(r['display_name'] +
                                    ('' if r['met'] else ' (missing)') for r in requirements) + text_gate, wordWrap=True))
            raw = item['output_json']
            value = json.loads(raw) if raw else None
            output = QPlainTextEdit(json.dumps(value, indent=2, ensure_ascii=False) if raw else 'No saved output.')
            output.setReadOnly(True)
            layout.addWidget(output)
            buttons = actions(layout, Rerun_This_Classifier=lambda _, c=classifier, n=name: self.rerun(c, n),
                              Run_With_Provider=lambda _, c=classifier, n=name: self.rerun(c, n, True),
                              View_Raw_JSON=lambda _, v=value: show_json(self, 'Classifier output', v))
            for key in ('Rerun_This_Classifier', 'Run_With_Provider'):
                buttons[key].setDisabled(self.context.commands.worker is not None)
                self.rerun_buttons.append(buttons[key])
            self.panels.addItem(panel, f"{item['name']}  ·  {item['state']}")
            if classifier == selected_classifier:
                self.panels.setCurrentWidget(panel)

    def load_preview(self, row):
        self.preview_request += 1
        self.preview_pool.clear()
        placeholder = QLabel('Original missing or preview unavailable.', alignment=Qt.AlignmentFlag.AlignCenter)
        if row['file_type'] == 'image':
            pixmap = QPixmap()
            if row['thumbnail'] and row['is_present'] and pixmap.loadFromData(row['thumbnail'], 'PNG'):
                placeholder.setPixmap(pixmap.scaled(240, 240, Qt.AspectRatioMode.KeepAspectRatio))
            self.preview.setWidget(placeholder)
            if row['is_present'] and row['llm_preview_path']:
                with self.context.open() as db:
                    bounds = image_sizes(settings(db).get('image_sizes', {})).initial
                worker = PreviewLoader(self.preview_request, row, self.context.work_folder, bounds)
                worker.signals.loaded.connect(self.apply_preview, Qt.ConnectionType.QueuedConnection)
                self.preview_pool.start(worker)
            return
        try:
            path = Path(self.path)
            if not row['is_present'] or not path.is_file():
                self.preview.setWidget(placeholder)
                return
            with self.context.open() as db:
                limit = settings(db).get('preview_chars', 8000)
            with path.open('rb') as source:
                data = source.read(limit*4+1)
            if b'\0' not in data:
                text = data.decode('utf-8', errors='replace')
                widget = QPlainTextEdit(text[:limit] + ('\n\n[Preview truncated]' if len(text)>limit else ''))
                widget.setReadOnly(True)
                self.preview.setWidget(widget)
                return
        except (OSError, ValueError):
            pass
        self.preview.setWidget(placeholder)

    def apply_preview(self, request, image):
        if request == self.preview_request and not image.isNull():
            label = self.preview.widget()
            if isinstance(label, QLabel):
                label.setPixmap(QPixmap.fromImage(image))

