import json
from datetime import datetime, timedelta
from pathlib import Path
from hashlib import sha256

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QInputDialog, QLabel, QLineEdit,
                               QListView, QMenu, QStackedWidget, QTableView)

from filecat.__main__ import edit_tag
from filecat.desktop import FILTER_TYPES, STATES, save_search, settings
from filecat.time_display import ADELAIDE, modified_time
from .models import CatalogueModel
from .widgets import Page, actions, form_dialog, open_path


class Browse(Page):
    detail_requested = Signal(int)

    def __init__(self, context):
        super().__init__(context)
        self.model = CatalogueModel(context)
        self.mode = 'table'
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.layout.addWidget(self.summary)
        actions(self.layout, Filters=self.filters, Clear=self.clear, Save_Search=self.save,
                Saved_Searches=self.load, Table=lambda: self.set_mode('table'),
                Thumbnails=lambda: self.set_mode('thumbnails'))
        self.views = QStackedWidget()
        self.layout.addWidget(self.views)
        self.table_view = QTableView()
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        self.table_view.setModel(self.model)
        self.table_view.setSortingEnabled(True)
        self.table_view.setColumnWidth(0, 390)
        self.thumbs = QListView()
        self.thumbs.setViewMode(QListView.ViewMode.IconMode)
        self.thumbs.setResizeMode(QListView.ResizeMode.Adjust)
        self.thumbs.setIconSize(QSize(128, 128))
        self.thumbs.setGridSize(QSize(155, 165))
        self.thumbs.setWordWrap(True)
        self.thumbs.setModel(self.model)
        for view in (self.table_view, self.thumbs):
            self.views.addWidget(view)
            view.doubleClicked.connect(lambda index: self.detail_requested.emit(index.row()))
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(lambda point, view=view: self.menu(view, point))

    def set_mode(self, mode):
        self.mode = mode
        self.model.thumbnails = mode == 'thumbnails'
        self.views.setCurrentIndex(int(self.model.thumbnails))
        self.model.layoutChanged.emit()

    def apply(self, filters, mode=None):
        self.model.reset(filters)
        self.summary.setText('  ·  '.join(f'{key.replace("_", " ")}: {value}' for key, value in filters.items())
                             or 'Present files · no additional filters')
        if mode is not None or filters.get('file_type') == 'image':
            self.set_mode(mode or 'thumbnails')

    def refresh(self):
        with self.context.open() as db:
            prefs = settings(db)
        namespace = sha256(str(self.context.path).encode()).hexdigest()[:16]
        self.model.cache = Path(prefs.get('cache_path', str(self.context.folder / 'thumbnails'))) / namespace
        self.model.cache_limit = prefs.get('cache_mb', 64)*1024*1024
        self.apply(self.model.filters, self.mode)

    def clear(self):
        self.apply({}, 'table')

    def filters(self):
        current = self.model.filters
        fields = {}
        for key, kind in FILTER_TYPES.items():
            value = current.get(key)
            if key in ('group', 'state', 'file_type', 'provider'):
                widget = QComboBox()
                widget.addItem('Any', None)
                choices = {
                    'state': [(s, s) for s in STATES],
                    'provider': [(p,p) for p in ('ollama','codex','python','rule')],
                }
                if key == 'group':
                    options = [(r['name'], r['group_id']) for r in
                               self.context.query('SELECT group_id,name FROM folder_group ORDER BY name')]
                elif key == 'file_type':
                    options = [(r['file_type'], r['file_type']) for r in
                               self.context.query('SELECT DISTINCT file_type FROM file ORDER BY file_type')]
                    if ('image','image') not in options:
                        options.insert(0, ('image','image'))
                else:
                    options = choices[key]
                for name, option in options:
                    widget.addItem(name, option)
                widget.setCurrentIndex(max(0, widget.findData(value)))
            elif kind is bool:
                widget = QCheckBox()
                widget.setChecked(current.get(key, True))
            else:
                if kind is list:
                    value = ', '.join(value or [])
                if key.startswith('modified_') and value is not None:
                    value = modified_time(value).date().isoformat()
                widget = QLineEdit(str(value or ''))
                if key.startswith('modified_'):
                    widget.setPlaceholderText('YYYY-MM-DD')
            fields[key] = widget
        if not form_dialog(self, 'Browse filters', [(k.replace('_',' ').title(), w) for k,w in fields.items()]):
            return
        try:
            filters = {}
            for key, widget in fields.items():
                if isinstance(widget, QComboBox):
                    value = widget.currentData()
                elif isinstance(widget, QCheckBox):
                    value = widget.isChecked()
                else:
                    value = widget.text().strip()
                    if value and FILTER_TYPES[key] is list:
                        value = [part.strip() for part in value.split(',') if part.strip()]
                    if value and key.startswith('modified_'):
                        date = datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=ADELAIDE)
                        value = int(date.timestamp())*10**9
                        if key == 'modified_max':
                            value = int((date + timedelta(days=1)).timestamp())*10**9-1
                if value is not None and value != '':
                    filters[key] = value
            self.apply(filters, None if filters.get('file_type') == 'image' else 'table')
        except ValueError as exc:
            self.error(exc)

    def save(self):
        name, ok = QInputDialog.getText(self, 'Save search', 'Name')
        if ok:
            filters, mode = self.model.filters.copy(), self.mode
            self.task(lambda db, *_: save_search(db, name, filters, mode), label=f'Save search {name}')

    def load(self):
        rows = {r['name']: r for r in self.context.query('SELECT * FROM saved_search ORDER BY name')}
        if rows:
            name, ok = QInputDialog.getItem(self, 'Saved searches', 'Search', list(rows), editable=False)
            if ok:
                self.apply(json.loads(rows[name]['filters_json']), rows[name]['view_mode'])

    def menu(self, view, point):
        index = view.indexAt(point)
        if not index.isValid():
            return
        row = self.model.rows[index.row()]
        path = row['path']
        menu = QMenu(self)
        menu.addAction('Open File', lambda: open_path(path))
        menu.addAction('Open Containing Folder', lambda: open_path(path, True))
        def copy_path():
            QApplication.clipboard().setText(path)
            self.context.commands.notice.emit('File path copied.')
        menu.addAction('Copy Path', copy_path)
        menu.addAction('Add Manual Tag', lambda: self.manual(path))
        menu.addAction('Run Classifier', lambda: self.run_classifier(row['file_id']))
        menu.addAction('Show File Details', lambda: self.detail_requested.emit(index.row()))
        menu.exec(view.viewport().mapToGlobal(point))

    def run_classifier(self, file_id):
        rows = self.context.query('SELECT classifier_id,name FROM eligible_classifier WHERE file_id=? ORDER BY name',
                                  (file_id,))
        if not rows:
            return self.error('No eligible classifiers for this file.')
        options = {row['name']: row['classifier_id'] for row in rows}
        name, ok = QInputDialog.getItem(self, 'Run classifier', 'Classifier', list(options), editable=False)
        if ok:
            self.task(self.context.operation('classifier', {'file':file_id, 'classifier':options[name]}),
                      label=f'Run {name}')

    def manual(self, path):
        name, ok = QInputDialog.getText(self, 'Manual tag', 'Canonical tag or alias')
        if ok:
            self.task(lambda db, *_: edit_tag(db, 'add', path, name), label=f'Add manual tag {name}')

