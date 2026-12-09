import re

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget

from filecat.catalog import now
from filecat.time_display import display_time
from .file_detail_page import choose_provider
from .widgets import Page, actions, populate


class Logs(Page):
    open_file = Signal(int)

    def __init__(self, context):
        super().__init__(context)
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs)
        review, history = QWidget(), QWidget()
        self.tabs.addTab(review, 'Needs attention')
        self.tabs.addTab(history, 'Application log')
        review_layout = QVBoxLayout(review)
        log_layout = QVBoxLayout(history)
        self.run = QLineEdit()
        self.run.setPlaceholderText('Run ID')
        self.severity = QComboBox()
        self.severity.addItems(['All severities','WARNING','ERROR','INFO'])
        self.group = QComboBox()
        self.provider = QComboBox()
        self.classifier = QComboBox()
        layout = QHBoxLayout()
        review_layout.addLayout(layout)
        for widget in (self.run,self.group,self.provider,self.classifier):
            layout.addWidget(widget)
        actions(review_layout, Apply_Filters=self.refresh)
        self.issues = self.table(['Run','File','Classifier','Provider','Issue','Created','Error'], review_layout)
        actions(review_layout, Copy_Error=self.copy_error, Retry=lambda: self.retry(False),
                Retry_With_Provider=lambda: self.retry(True), Open_File=self.open_issue, Dismiss=self.dismiss)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        log_layout.addWidget(self.severity)
        log_layout.addWidget(self.log)
        self.severity.currentIndexChanged.connect(self.refresh)
        self.rows = []

    def refresh(self):
        for box, table, key, title in ((self.group,'folder_group','group_id','All groups'),
                (self.provider,'llm_provider','provider_id','All providers'),
                (self.classifier,'classifier','classifier_id','All classifiers')):
            previous = box.currentData()
            box.clear()
            box.addItem(title,None)
            for row in self.context.query(f'SELECT {key},name FROM {table} ORDER BY name'):
                box.addItem(row['name'],row[key])
            box.setCurrentIndex(max(0,box.findData(previous)))
        run = self.run.text().strip() or None
        group,provider,classifier = (b.currentData() for b in (self.group,self.provider,self.classifier))
        severity = self.severity.currentText()
        self.rows = self.context.query('''SELECT i.*,f.path,c.name,p.name AS provider FROM current_issue i
            JOIN file f USING(file_id) JOIN classifier c USING(classifier_id) LEFT JOIN llm_provider p USING(provider_id)
            WHERE (? IS NULL OR i.run_id=?) AND (? IS NULL OR i.provider_id=?)
            AND (? IS NULL OR i.classifier_id=?) AND (? IS NULL OR EXISTS(SELECT 1 FROM file_group g
            WHERE g.file_id=i.file_id AND g.group_id=?)) ORDER BY i.issue_id DESC LIMIT 500''',
                                        (run,run,provider,provider,classifier,classifier,group,group))
        rows = [dict(row, created_at=display_time(row['created_at'])) for row in self.rows]
        populate(self.issues,rows,('run_id','path','name','provider','issue_type','created_at','message'))
        for index, row in enumerate(rows):
            self.issues.item(index, 6).setToolTip(row['message'] or '')
        try:
            with (self.context.folder/'filecat.log').open('rb') as stream:
                stream.seek(0,2)
                stream.seek(max(0,stream.tell()-65536))
                lines = stream.read().decode('utf-8',errors='replace').splitlines()
            # Display only FileCat's known, sanitized message format. Historical logs can contain raw provider messages.
            safe = re.compile(r'(?:\[\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d AC[DS]T\] )?'
                              r'(?:(WARNING): (?:FileCat issue: .+ failed for .+: .{1,500}'
                              r'|.+ failed for .+: (?:refused|invalid output|provider error) \(\w+\))'
                              r'|(ERROR): Command failed \(\w+\))')
            lines = [line for line in lines if (match := safe.fullmatch(line)) and
                     (severity == 'All severities' or severity in match.groups())]
            if any(v is not None for v in (run,group,provider,classifier)):
                lines = [f"{r['created_at']}  {r['name']}  {r['message']}" for r in rows]
            self.log.setPlainText('\n'.join(lines[-250:]))
        except OSError:
            self.log.clear()

    def selected(self):
        i = self.issues.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def copy_error(self):
        row = self.selected()
        if row:
            QApplication.clipboard().setText(row['message'] or '')
            self.context.commands.notice.emit('Error copied.')

    def retry(self, explicit):
        row = self.selected()
        if row:
            provider = choose_provider(self,self.context) if explicit else row['provider_id']
            if explicit and provider is None:
                return
            self.task(self.context.operation('review',{'file':row['file_id'],'classifier':row['classifier_id'],
                                                       'provider':provider}), label='Retry classification issue')

    def open_issue(self):
        row = self.selected()
        if row:
            self.open_file.emit(row['file_id'])

    def dismiss(self):
        row = self.selected()
        if row:
            def command(db,*_):
                with db:
                    db.execute('UPDATE classification_issue SET resolved_at=? WHERE issue_id=?',(now(),row['issue_id']))
            self.task(command, label='Dismiss classification issue')

