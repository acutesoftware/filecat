import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QLabel, QLineEdit, QListWidget, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from filecat.catalog import encode, now, transaction
from filecat.time_display import display_time
from .widgets import Page, actions, populate


COMMANDS = {'scan':'Scan','pending':'Classify Pending','classifier':'Run Classifier',
            'review':'Retry Review Items','refresh':'Refresh Missing Files'}
DESCRIPTIONS = {
    'pending': 'Classify pending files already in the catalogue. Scan first to add new files.',
    'scan': 'Update the catalogue and thumbnails from disk.',
    'classifier': 'Run one classifier on matching files, including files with an existing result.',
    'review': 'Retry outstanding classification issues.',
    'refresh': 'Rescan the selected folders to update which files are present.',
}


class Jobs(Page):
    run_log = Signal(int)

    def __init__(self, context):
        super().__init__(context)
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs)
        recent, reusable = QWidget(), QWidget()
        self.tabs.addTab(recent, 'Classification runs')
        self.tabs.addTab(reusable, 'Saved jobs')
        runs = QVBoxLayout(recent)
        jobs = QVBoxLayout(reusable)
        self.jobs = self.table(['Saved job','Command','Enabled'], jobs)
        self.buttons = actions(jobs, New_Job=lambda: self.edit(True), Edit=self.edit,
                Run_Selected_Job=self.run_job, Stop=context.commands.stop,
                Duplicate=lambda: self.edit(True,True), Disable=self.disable, Copy_CLI_Command=self.copy)
        self.status = QLabel('Use New Job to save a command or save and run it immediately.', wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        jobs.addWidget(self.status)
        self.runs = self.table(['Run','Started','Seconds','Stop reason','Outputs','Failures','Tokens','Providers'], runs)
        self.runs.cellDoubleClicked.connect(lambda row,_: self.run_log.emit(self.run_rows[row]['run_id']))
        self.rows,self.run_rows = [],[]
        self.selected_id = None
        self.active_job = None
        self.jobs.itemSelectionChanged.connect(self.update_buttons)
        context.commands.busy.connect(self.job_busy)
        context.commands.progress.connect(self.job_progress)
        context.commands.succeeded.connect(self.job_result)
        context.commands.failed.connect(self.job_failed)
        self.update_buttons()

    def refresh(self):
        previous = self.selected()
        selected_id = self.selected_id or (previous['saved_job_id'] if previous else None)
        self.rows = self.context.query('SELECT * FROM saved_job ORDER BY name')
        for row in self.rows:
            row['label'] = COMMANDS.get(row['command_name'],row['command_name'])
        populate(self.jobs,self.rows,('name','label','enabled'))
        if self.rows:
            index = next((i for i, row in enumerate(self.rows) if row['saved_job_id']==selected_id), 0)
            self.jobs.selectRow(index)
        self.selected_id = None
        self.update_buttons()
        self.run_rows = self.context.query('''SELECT r.*,round((julianday(finished_at)-julianday(started_at))*86400,1) AS seconds,
            coalesce((SELECT group_concat(backend || '/' || coalesce(nullif(model,''),'default') ||
            ' (' || outputs || ')', ', ') FROM run_provider_total WHERE run_id=r.run_id),
            (SELECT group_concat(label, ', ') FROM (SELECT backend || '/' || coalesce(model,'default') ||
            ' (' || count(*) || ')' AS label FROM file_classifier_output WHERE run_id=r.run_id
            GROUP BY backend,model))) AS providers FROM classification_run r ORDER BY run_id DESC LIMIT 200''')
        rows = [dict(row, started_at=display_time(row['started_at'])) for row in self.run_rows]
        populate(self.runs,rows,('run_id','started_at','seconds','stop_reason','outputs_saved',
                                          'failures','reported_tokens','providers'))

    def selected(self):
        index = self.jobs.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def update_buttons(self):
        row = self.selected()
        busy = self.context.commands.worker is not None
        for key in ('Edit','Duplicate','Copy_CLI_Command'):
            self.buttons[key].setEnabled(row is not None and not busy)
        for key in ('Run_Selected_Job','Disable'):
            self.buttons[key].setEnabled(bool(row and row['enabled'] and not busy))
        self.buttons['New_Job'].setEnabled(not busy)
        self.buttons['Stop'].setEnabled(busy)

    def job_busy(self, active):
        if not active:
            self.active_job = None
        self.update_buttons()

    def job_progress(self, event):
        if event['type'] == 'job_saved':
            self.selected_id = event['job_id']
        if self.active_job and event['type'] in ('scan_started','file_started'):
            current = event.get('path') or event['root']
            self.status.setText(f'Running {self.active_job} · {current}')

    def job_result(self, result):
        if not self.active_job:
            return
        if result == 'Stopped':
            self.status.setText(f'Stopped {self.active_job}.')
        elif isinstance(result, dict) and 'file_observations' in result:
            self.status.setText(f"{self.active_job} finished. {result['file_observations']} file observations.")
        elif isinstance(result, dict) and 'run_id' in result:
            reason = result['stop_reason'].replace('_', ' ')
            self.status.setText(f"{self.active_job} · Run {result['run_id']} · {reason}. "
                                f"{result['outputs_saved']} saved, {result['failures']} failed.")
        elif isinstance(result, dict) and 'job_id' in result:
            self.status.setText(f'Saved {self.active_job}. Select Run Selected Job when ready.')

    def job_failed(self, message):
        if self.active_job:
            self.status.setText(f'{self.active_job} · {message}')

    def start_job(self, name, command, message):
        self.active_job = name
        self.status.setText(message)
        if not self.context.submit(command, label=f'Job {name}'):
            self.active_job = None
            self.status.setText('Another FileCat operation is running.')

    def edit(self, new=False, duplicate=False):
        row = self.selected() if not new or duplicate else {}
        if row is None:
            return
        params = json.loads(row['parameters_json']) if row else {}
        name = QLineEdit(row.get('name','') + (' copy' if duplicate else ''))
        command = QComboBox()
        for key,label in COMMANDS.items():
            command.addItem(label,key)
        command.setCurrentIndex(max(0,command.findData(row.get('command_name','pending'))))
        groups = self.context.query('SELECT group_id,name,enabled FROM folder_group ORDER BY name')
        selected_ids = params.get('groups', [])
        known_ids = {group['group_id'] for group in groups}
        groups.extend({'group_id':gid,'name':f'Missing group #{gid}','enabled':0}
                      for gid in selected_ids if gid not in known_ids)
        selection = QListWidget()
        selection.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        for group in groups:
            selection.addItem(group['name'] + (' (unavailable)' if not group['enabled'] else ''))
            selection.item(selection.count()-1).setSelected(group['group_id'] in selected_ids)
        classifiers = QComboBox()
        classifiers.addItem('Select a classifier',None)
        for c in self.context.query('SELECT classifier_id,name FROM classifier WHERE enabled ORDER BY name'):
            classifiers.addItem(c['name'],c['classifier_id'])
        classifiers.setCurrentIndex(max(0,classifiers.findData(params.get('classifier'))))
        local = QCheckBox(checked=params.get('local_only',False))
        minutes = QSpinBox(minimum=1,maximum=1440,value=params.get('minutes',60))
        enabled = QCheckBox(checked=bool(row.get('enabled',1)))
        dialog = QDialog(self)
        dialog.setWindowTitle('New job' if new else 'Edit job')
        form = QFormLayout(dialog)
        description = QLabel(wordWrap=True)
        form.addRow('Name', name)
        form.addRow('Command', command)
        form.addRow(description)
        form.addRow('Folder groups (empty means all enabled)', selection)
        form.addRow('Classifier', classifiers)
        form.addRow('Local providers only', local)
        form.addRow('Maximum minutes', minutes)
        form.addRow('Enabled', enabled)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        run_button = box.addButton('Save and Run', QDialogButtonBox.ButtonRole.ActionRole)
        save_button = box.button(QDialogButtonBox.StandardButton.Save)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        run_button.clicked.connect(lambda: dialog.done(2))
        form.addRow(box)

        def update_form(*_):
            kind = command.currentData()
            uses_model = kind not in ('scan', 'refresh')
            description.setText(DESCRIPTIONS[kind])
            form.setRowVisible(classifiers, kind == 'classifier')
            form.setRowVisible(local, uses_model)
            form.setRowVisible(minutes, uses_model)
            valid = bool(name.text().strip()) and (kind != 'classifier' or classifiers.currentData() is not None)
            save_button.setEnabled(valid)
            run_button.setEnabled(valid and enabled.isChecked())

        for signal in (name.textChanged, command.currentIndexChanged, classifiers.currentIndexChanged, enabled.toggled):
            signal.connect(update_form)
        update_form()
        result = dialog.exec()
        if not result:
            return
        kind = command.currentData()
        value = name.text().strip()
        if not value or (kind=='classifier' and classifiers.currentData() is None):
            return self.error('Enter a name and select a classifier for Run Classifier jobs.')
        parameters = {'groups':[groups[selection.row(item)]['group_id'] for item in selection.selectedItems()],
                      'classifier':classifiers.currentData() if kind=='classifier' else None,
                      'local_only':local.isChecked(),'minutes':minutes.value()}
        active = enabled.isChecked()
        run_now = result == 2
        operation = self.context.operation(kind, parameters)

        def save(db, cancel, emit):
            with transaction(db):
                existing = db.execute('SELECT saved_job_id FROM saved_job WHERE name=?', (value,)).fetchone()
                if existing and (new or existing[0] != row['saved_job_id']):
                    raise ValueError(f'A job named {value} already exists.')
                if new:
                    job_id = db.execute('INSERT INTO saved_job(name,command_name,parameters_json,enabled,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                                        (value,kind,encode(parameters),active,now(),now())).lastrowid
                else:
                    job_id = row['saved_job_id']
                    db.execute('UPDATE saved_job SET name=?,command_name=?,parameters_json=?,enabled=?,updated_at=? WHERE saved_job_id=?',
                               (value,kind,encode(parameters),active,now(),job_id))
            emit({'type':'job_saved','job_id':job_id})
            if run_now:
                return operation(db, cancel, emit)
            return {'job_id':job_id}

        self.start_job(value, save, f'Saving {value} and starting work…' if run_now else f'Saving {value}…')

    def run_job(self):
        row = self.selected()
        if row and row['enabled']:
            name = row['name']
            operation = self.context.operation(row['command_name'],json.loads(row['parameters_json']))
            self.start_job(name, operation, f'Running {name}…')

    def disable(self):
        row = self.selected()
        if row:
            def command(db,*_):
                with db:
                    db.execute('UPDATE saved_job SET enabled=0,updated_at=? WHERE saved_job_id=?',(now(),row['saved_job_id']))
            self.task(command, label=f"Disable job {row['name']}")

    def copy(self):
        row = self.selected()
        if row:
            from filecat.locations import DEFAULT_CONFIG, PROJECT
            config = self.context.config_path or DEFAULT_CONFIG
            db = self.context.path.relative_to(self.context.folder)
            # Single-quoted PowerShell literals preserve spaces and metacharacters in Windows paths.
            def quote(value):
                return "'" + str(value).replace("'", "''") + "'"
            from config import PROD_FOLDER
            from pathlib import Path
            argv = [Path(PROD_FOLDER)/'.venv'/'Scripts'/'python.exe','-B','-m','filecat',
                    '--config',config,'--db',db,'job',row['saved_job_id']]
            command = f'Push-Location -LiteralPath {quote(PROJECT)}; try {{ & '
            command += ' '.join(map(quote,argv)) + ' } finally { Pop-Location }'
            QApplication.clipboard().setText(command)
            self.context.commands.notice.emit('CLI command copied.')

