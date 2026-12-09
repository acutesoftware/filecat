from datetime import datetime
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QLabel, QListWidget, QSpinBox, QSplitter, QTableWidgetItem,
                               QTextBrowser, QVBoxLayout, QWidget)

from filecat.time_display import ADELAIDE, display_time
from filecat.desktop import settings
from .widgets import Page, actions, form_dialog


class Dashboard(Page):
    def __init__(self, context):
        super().__init__(context)
        self.layout.addWidget(QLabel('Current job'))
        self.live = QLabel()
        self.live.setTextFormat(Qt.TextFormat.PlainText)
        self.live.setWordWrap(True)
        self.live.setText('Idle. No job has run in this session.')
        self.layout.addWidget(self.live)
        self.minutes = QSpinBox(minimum=1, maximum=1440, suffix=' min')
        with context.open() as db:
            self.default_minutes = settings(db).get('minutes', 60)
        self.minutes.setValue(self.default_minutes)
        self.minutes.setToolTip('Maximum processing time')
        buttons = actions(self.layout, Process_new_files=lambda: self.start('classify'),
                          Advanced=lambda: self.advanced.setVisible(self.advanced.isHidden()),
                          Stop_current_work=context.commands.stop)
        self.layout.itemAt(self.layout.count()-1).layout().insertWidget(1, self.minutes)
        self.layout.addWidget(QLabel('Scan enabled folders, prepare image previews, and analyse files that need work.',
                                     wordWrap=True))
        self.advanced = QWidget()
        tools = QVBoxLayout(self.advanced)
        tools.setContentsMargins(0, 0, 0, 0)
        actions(tools, Scan_folders_only=lambda: self.start('scan'),
                Process_pending_classifications=lambda: self.start('pending'),
                Retry_reviewable_failures=lambda: self.start('review'))
        actions(tools, Run_local_providers_only=lambda: self.start('pending', True),
                Force_Reclassify_All=lambda: self.start('reclassify'),
                Rebuild_missing_previews=lambda: self.start('previews'))
        self.advanced.hide()
        self.layout.addWidget(self.advanced)
        self.stop_button = buttons['Stop_current_work']
        self.stop_button.setEnabled(False)
        sections = QSplitter(Qt.Orientation.Vertical)
        self.layout.addWidget(sections, 1)
        activity = QWidget()
        activity_layout = QVBoxLayout(activity)
        activity_layout.setContentsMargins(0, 0, 0, 0)
        activity_layout.addWidget(QLabel('Recent file activity · last 100 classifier attempts in this session'))
        self.activity = self.table(['Adelaide time', 'File', 'Classifier', 'Status'], activity_layout)
        self.activity.setColumnWidth(0, 112)
        self.activity.setColumnWidth(1, 250)
        self.activity.setColumnWidth(2, 150)
        sections.addWidget(activity)
        self.overview = QTextBrowser()
        sections.addWidget(self.overview)
        sections.setStretchFactor(0, 2)
        sections.setStretchFactor(1, 1)
        self.started = None
        self.started_time = ''
        self.job_name = ''
        self.run_id = None
        self.job_state = ''
        self.final_elapsed = 0
        self.active_attempt = None
        self.root = self.current = self.message = ''
        self.saved = self.failures = 0
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.update_status)
        context.commands.progress.connect(self.progress)
        context.commands.busy.connect(self.busy)
        context.commands.stopping.connect(self.stopping)
        context.commands.succeeded.connect(self.finished)
        context.commands.failed.connect(self.failed)

    def start(self, name, local=False):
        label = 'Run local providers only' if local else {
            'scan': 'Scan folders', 'classify': 'Process new files',
            'pending': 'Process pending classifications', 'review': 'Retry reviewable failures',
            'reclassify': 'Force Reclassify All', 'previews': 'Rebuild missing previews',
        }[name]
        groups = self.context.query('SELECT group_id,name FROM folder_group WHERE enabled ORDER BY sort_order')
        if not groups:
            return self.error('Add an enabled folder in Setup before processing files.')
        if name != 'reclassify':
            self.task(self.context.operation(name, {'groups': [g['group_id'] for g in groups],
                                                    'minutes': self.minutes.value(), 'local_only': local}), label=label)
            return
        selection = QListWidget()
        selection.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        for group in groups:
            selection.addItem(group['name'])
            selection.item(selection.count()-1).setSelected(True)
        minutes = QSpinBox(minimum=1, maximum=1440)
        minutes.setValue(self.minutes.value())
        fields = [('Enabled folder groups', selection),
                  ('Routing', QLabel(('Local providers only. ' if local else '') + 'Folder local-only rules apply.'))]
        if name == 'reclassify':
            explanation = QLabel(
                'Rerun every eligible classifier on catalogued files in the selected groups, '
                'including files with existing results. Each result is replaced only after a successful run. '
                'Manual tags are kept.', wordWrap=True)
            fields.insert(0, ('', explanation))
        if name != 'scan':
            fields.append(('Maximum minutes', minutes))
        accept_text = 'Force Reclassify' if name == 'reclassify' else 'Run'
        if form_dialog(self, label, fields, accept_text=accept_text):
            ids = [groups[selection.row(item)]['group_id'] for item in selection.selectedItems()]
            if groups and not ids:
                return self.error('Select at least one folder group.')
            self.task(self.context.operation(name, {'groups': ids, 'minutes': minutes.value(), 'local_only': local}),
                      label=label)

    def refresh(self):
        with self.context.open() as db:
            new_default = settings(db).get('minutes', 60)
        if new_default != self.default_minutes:
            self.default_minutes = new_default
            self.minutes.setValue(new_default)
        counts = self.context.query("""SELECT
            (SELECT count(*) FROM file WHERE is_present) AS 'Present files',
            (SELECT count(*) FROM file WHERE is_present AND llm_tags_done='Y') AS 'Initial tags complete',
            (SELECT count(*) FROM file WHERE is_present AND llm_tags_done='N') AS 'Awaiting initial tags',
            (SELECT count(*) FROM pending_classifier WHERE NOT is_initial_tagger) AS 'Specialist work pending',
            (SELECT count(*) FROM current_classifier_output) AS 'Current outputs',
            (SELECT count(*) FROM current_issue) AS 'Issues to review',
            (SELECT count(DISTINCT file_id) FROM current_issue WHERE issue_type='blocked') AS 'Blocked files'""")[0]
        last = self.context.query('''SELECT *, round((julianday(finished_at)-julianday(started_at))*86400,1) AS seconds
                                      FROM classification_run ORDER BY run_id DESC LIMIT 1''')
        providers = self.context.query('SELECT backend,model,count(*) AS total FROM current_classifier_output GROUP BY backend,model')
        tokens = self.context.query('SELECT coalesce(sum(reported_tokens),0) AS tokens FROM classification_run')[0]
        lines = [f'{key}  {value}' for key, value in counts.items()]
        if last:
            row = last[0]
            lines += ['', f"Last run  {display_time(row['started_at'])}  |  {row['seconds']} seconds  |  {row['stop_reason']}",
                      f"Saved outputs  {row['outputs_saved']}"]
        lines += ['', f"Reported tokens  {tokens['tokens']}"]
        lines += [f"{r['backend']} / {r['model'] or 'default'}  {r['total']}" for r in providers]
        self.overview.setPlainText('\n'.join(lines))

    def busy(self, active):
        self.stop_button.setEnabled(active)
        if active:
            self.started = monotonic()
            self.started_time = datetime.now(ADELAIDE).strftime('%H:%M:%S %Z')
            self.job_name = self.context.commands.label
            self.run_id = None
            self.job_state = 'Starting'
            self.saved = self.failures = 0
            self.root = self.current = self.message = ''
            self.timer.start()
        else:
            if self.started is not None:
                self.final_elapsed = int(monotonic() - self.started)
            self.timer.stop()
        self.update_status()

    def progress(self, event):
        kind = event['type']
        if kind == 'run_started':
            self.run_id = event['run_id']
        elif kind == 'scan_started':
            self.root = event['root']
            self.current = 'Scanning folder…'
        elif kind == 'scan_progress':
            self.current = f"Scanning · {event['count']} found in this root · {Path(event['path']).name}"
        elif kind == 'preview_started':
            self.current = f"Creating previews · {Path(event['path']).name}"
        elif kind == 'file_started':
            self.root = event.get('root') or self.root
            self.current = f"{Path(event['path']).name} · {event['classifier']}"
            self.record_attempt(event, 'Running')
        elif kind == 'output_saved':
            self.saved += 1
            self.record_attempt(event, 'Saved')
        elif kind == 'file_skipped':
            self.record_attempt(event, 'Skipped')
        elif kind == 'warning':
            self.failures += 1
            self.message = event['message']
            if 'file_id' in event:
                self.record_attempt(event, 'Failed')
        if self.job_state == 'Starting':
            self.job_state = 'Running'
        self.update_status()

    def record_attempt(self, event, status):
        key = (event['file_id'], event['classifier'])
        if self.active_attempt == key:
            self.activity.item(0, 3).setText(status)
            if status == 'Failed':
                self.activity.item(0, 3).setToolTip(event['message'])
        else:
            self.activity.insertRow(0)
            values = (datetime.now(ADELAIDE).strftime('%H:%M:%S %Z'), Path(event['path']).name,
                      event['classifier'], status)
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 1:
                    item.setToolTip(event['path'])
                elif col == 3 and status == 'Failed':
                    item.setToolTip(event['message'])
                self.activity.setItem(0, col, item)
            if self.activity.rowCount() > 100:
                self.activity.removeRow(100)
        self.active_attempt = key if status == 'Running' else None

    def stopping(self):
        self.job_state = 'Stopping'
        self.stop_button.setEnabled(False)
        self.message = 'Stop requested. Waiting for the current operation to finish.'
        self.update_status()

    def finished(self, result):
        state = 'Finished'
        if isinstance(result, dict) and 'run_id' in result:
            self.run_id = result['run_id']
            self.saved, self.failures = result['outputs_saved'], result['failures']
            reason = result['stop_reason']
            if reason != 'no_work':
                state = reason.replace('_', ' ').capitalize()
            elif not (self.saved or self.failures):
                self.message = 'No eligible work.'
        elif isinstance(result, dict) and 'file_observations' in result:
            self.message = f"{result['file_observations']} file observations."
        elif isinstance(result, dict) and 'previews_generated' in result:
            self.message = f"{result['previews_generated']} image assets updated · {result['preview_failures']} errors."
        elif result == 'Stopped':
            state = 'Cancelled'
        self.finish_state(state)

    def failed(self, message):
        self.message = message
        self.finish_state('Failed')

    def finish_state(self, state):
        self.job_state = state
        self.current = ''
        if self.active_attempt is not None:
            self.activity.item(0, 3).setText(state)
            self.active_attempt = None
        self.update_status()

    def update_status(self):
        if self.started is None:
            return
        elapsed = int(monotonic() - self.started) if self.timer.isActive() else self.final_elapsed
        run = f' · Run {self.run_id}' if self.run_id is not None else ''
        lines = [f'{self.job_name}{run} · {self.job_state}',
                 f'Started {self.started_time} · {elapsed} s elapsed · {self.saved} saved · {self.failures} failed',
                 self.root, self.current, self.message]
        self.live.setText('\n'.join(line for line in lines if line))

