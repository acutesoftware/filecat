import json

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QDialog, QLabel, QListWidget, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QSplitter,QStackedWidget,QHBoxLayout,QTabWidget,QVBoxLayout,QWidget)

from filecat.desktop import settings
from .browse_page import Browse
from .classifiers_page import Classifiers
from .config_page import Configuration
from .dashboard_page import Dashboard
from .file_detail_page import FileDetail
from .folders_page import Folders
from .jobs_page import Jobs
from .logs_page import Logs
from .providers_page import Providers
from .settings_page import Settings
from .tags_page import Tags


class Setup(QTabWidget):
    def refresh(self):
        self.currentWidget().refresh()


class MainWindow(QMainWindow):
    names = ['Home', 'Browse', 'Review', 'History', 'Setup']

    def __init__(self, context, preferences=None):
        super().__init__()
        self.context = context
        self.prefs = preferences if preferences is not None else QSettings('FileCat','FileCat')
        self.closing = False
        self.detail_row = None
        self.setWindowTitle('FileCat')
        self.resize(1160, 660)
        central = QWidget()
        left = QHBoxLayout(central)
        self.setCentralWidget(central)
        self.nav = QListWidget()
        self.nav.addItems(self.names)
        self.nav.setFixedWidth(132)
        left.addWidget(self.nav)
        right = QWidget()
        left.addWidget(right,1)
        layout = QVBoxLayout(right)
        self.title = QLabel()
        font = self.title.font()
        font.setPointSize(font.pointSize()+5)
        font.setBold(True)
        self.title.setFont(font)
        layout.addWidget(self.title)
        self.action_status = QLabel(wordWrap=True)
        self.action_status.setTextFormat(Qt.TextFormat.PlainText)
        self.action_status.hide()
        layout.addWidget(self.action_status)
        self.action_progress = QProgressBar()
        self.action_progress.setRange(0, 0)
        self.action_progress.hide()
        layout.addWidget(self.action_progress)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack,1)
        self.browse = Browse(context)
        self.detail = FileDetail(context)
        self.jobs,self.logs = Jobs(context),Logs(context)
        self.folders,self.tags = Folders(context),Tags(context)
        self.classifiers = Classifiers(context)
        self.dashboard = Dashboard(context)
        self.settings_page = Settings(context)
        self.providers = Providers(context)
        self.setup = Setup()
        for label, page in [('Folders', self.folders), ('Providers', self.providers),
                            ('Classifiers', self.classifiers), ('Tags', self.tags),
                            ('Settings', self.settings_page), ('Import/Export', Configuration(context))]:
            self.setup.addTab(page,label)
        self.setup.currentChanged.connect(self.refresh)
        self.pages = [self.dashboard,self.browse,self.logs,self.jobs,self.setup]
        for page in [*self.pages,self.detail]:
            self.stack.addWidget(page)
        for key,page in [('detail',self.detail),('folders',self.folders),('classifiers',self.classifiers)]:
            split = self.prefs.value(f'{key}_split')
            if split:
                page.splitter.restoreState(split)
        self.db_status = QLabel(str(context.path))
        self.status_provider = QLabel()
        self.operation = QLabel('Idle')
        self.last_error = QLabel()
        for label,width in [(self.db_status,360),(self.status_provider,180),(self.operation,260),(self.last_error,300)]:
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setMaximumWidth(width)
            self.statusBar().addWidget(label)
        self.db_status.setToolTip(str(context.path))
        self.stop_operation = QPushButton('Stop')
        self.stop_operation.hide()
        self.stop_operation.clicked.connect(context.commands.stop)
        self.statusBar().addPermanentWidget(self.stop_operation)
        self.nav.currentRowChanged.connect(self.navigate)
        self.browse.detail_requested.connect(self.show_detail)
        self.detail.back.connect(lambda: self.navigate(self.nav.currentRow()))
        self.detail.step.connect(self.step)
        self.jobs.run_log.connect(self.show_run)
        self.logs.open_file.connect(self.open_issue)
        self.folders.browse_group.connect(lambda group: self.show_filters({'group':group}))
        self.tags.browse_tag.connect(lambda tag: self.show_filters({'all_tags':[tag]}))
        context.commands.busy.connect(self.busy)
        context.commands.progress.connect(self.progress)
        context.commands.succeeded.connect(self.completed)
        context.commands.failed.connect(self.failed)
        context.commands.stopping.connect(self.stopping)
        context.commands.notice.connect(self.notice)
        self.stack.currentChanged.connect(self.update_action_progress)
        geometry = self.prefs.value('geometry')
        if geometry:
            self.restoreGeometry(geometry)
        with context.open() as db:
            view = settings(db).get('view','table')
        try:
            self.browse.apply(json.loads(self.prefs.value('filters','{}')),self.prefs.value('view',view))
        except ValueError:
            self.browse.clear()
        self.nav.setCurrentRow(max(0,min(len(self.pages)-1,int(self.prefs.value('page_v05',0)))))
        self.update_provider()

    def navigate(self, index):
        if index < 0:
            return
        page = self.pages[index]
        self.title.setText(self.names[index])
        self.stack.setCurrentWidget(page)
        self.refresh()

    def refresh(self):
        try:
            self.stack.currentWidget().refresh()
        except Exception as exc:
            self.failed(f'Could not refresh the current page ({type(exc).__name__}).')

    def show_filters(self, filters):
        self.nav.setCurrentRow(1)
        self.navigate(1)
        self.browse.apply(filters)

    def show_detail(self, index):
        self.detail_row = index
        self.show_file(self.browse.model.rows[index]['file_id'])

    def show_file(self, file_id):
        self.detail.file_id = file_id
        self.title.setText('File Details')
        self.stack.setCurrentWidget(self.detail)
        self.refresh()

    def open_issue(self,file_id):
        self.detail_row = None
        self.show_file(file_id)

    def step(self, delta):
        if self.detail_row is None:
            return
        index = self.detail_row+delta
        model = self.browse.model
        if index == len(model.rows) and model.canFetchMore():
            model.fetchMore()
        if 0 <= index < len(model.rows):
            self.show_detail(index)

    def show_run(self, run_id):
        self.logs.run.setText(str(run_id))
        self.logs.tabs.setCurrentIndex(0)
        self.nav.setCurrentRow(2)
        self.navigate(2)

    def busy(self, active):
        self.operation.setText('Starting' if active else 'Idle')
        self.operation.setToolTip('')
        self.stop_operation.setVisible(active)
        self.stop_operation.setEnabled(active)
        self.update_action_progress()
        for button in self.stack.findChildren(QPushButton):
            if button.text() in {'Process new files', 'Scan folders only', 'Process pending classifications',
                                  'Run local providers only', 'Retry reviewable failures', 'Force Reclassify All',
                                  'Rebuild missing previews', 'Test Draft', 'Test Text', 'Test Image',
                                  'Scan This Group', 'Retry', 'Retry With Provider'}:
                button.setDisabled(active)
        if active:
            self.notice(f'{self.context.commands.label} in progress…')
            self.last_error.clear()
        else:
            if self.closing:
                self.close()
                return
            self.update_provider()
            self.refresh()

    def update_action_progress(self, *_):
        detail_has_progress = self.stack.currentWidget() is self.detail and self.detail.rerun_started is not None
        self.action_progress.setVisible(self.context.commands.worker is not None and not detail_has_progress)

    def update_provider(self):
        from filecat.desktop import router
        with self.context.open() as db:
            routing = router(db,self.context.config)
        provider = routing.providers.get(routing.default)
        self.status_provider.setText(provider[0] if provider else 'No default provider')

    def progress(self, event):
        if event['type']=='warning':
            self.failed(event['message'])
        elif event['type'] in ('scan_started','scan_progress','preview_started','file_started'):
            from pathlib import Path
            state = {'scan_started':'Scanning','scan_progress':'Scanning',
                     'preview_started':'Creating previews','file_started':'Classifying'}[event['type']]
            detail = Path(event.get('path') or event['root']).name
            if event.get('classifier'):
                detail += f" · {event['classifier']}"
            message = f'{state} · {detail}'
            self.operation.setText(message)
            self.operation.setToolTip(message)
            if event.get('provider'):
                self.status_provider.setText(event['provider'])
        if (event['type'] in ('output_saved', 'warning') and self.stack.currentWidget() is self.detail
                and event.get('file_id') == self.detail.file_id):
            self.refresh()

    def failed(self,message):
        self.last_error.setText(message)
        self.last_error.setToolTip(message)
        self.notice(f'{self.context.commands.label or "FileCat"} · {message}')

    def notice(self, message):
        self.action_status.setText(message)
        self.action_status.show()

    def stopping(self):
        self.stop_operation.setEnabled(False)
        self.notice(f'{self.context.commands.label} · Stop requested. Waiting for the current operation to finish.')

    def completed(self,result):
        if self.closing:
            return
        label = self.context.commands.label
        if isinstance(result, dict) and 'run_id' in result:
            reason = result['stop_reason']
            saved, failures = result['outputs_saved'], result['failures']
            if reason == 'no_work':
                outcome = 'Finished' if saved or failures else 'No eligible work'
            else:
                outcome = reason.replace('_', ' ').capitalize()
            status = f"Run {result['run_id']} · {outcome}. {saved} saved, {failures} failed."
        elif isinstance(result, dict) and 'file_observations' in result:
            status = f"Finished. {result['file_observations']} file observations."
        elif isinstance(result, dict) and 'previews_generated' in result:
            status = f"{result['previews_generated']} image assets updated, {result['preview_failures']} errors."
        elif isinstance(result, str):
            status = result.splitlines()[0]
        else:
            status = 'Completed.'
        self.notice(f'{label} · {status}')
        if isinstance(result,str):
            dialog = QMessageBox(QMessageBox.Icon.Information,'FileCat',result,parent=self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.open()
        elif isinstance(result,dict) and 'draft_results' in result:
            dialog = QDialog(self)
            dialog.setWindowTitle('Draft results')
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            split = QSplitter()
            layout = QVBoxLayout(dialog)
            layout.addWidget(split)
            results = result['draft_results']
            raw = QPlainTextEdit('\n\n'.join(f"File {r['file_id']}\n{r.get('raw',r.get('error',''))}" for r in results))
            parsed = QPlainTextEdit(json.dumps([{k:v for k,v in r.items() if k!='raw'} for r in results],
                                               indent=2,ensure_ascii=False))
            for panel in (raw,parsed):
                panel.setReadOnly(True)
                split.addWidget(panel)
            dialog.resize(850,450)
            dialog.open()

    def closeEvent(self,event):
        if self.context.commands.worker:
            event.ignore()
            if self.closing:
                return
            box = QMessageBox(QMessageBox.Icon.Question,'Work in progress','FileCat is running an operation.',parent=self)
            keep = box.addButton('Keep FileCat open',QMessageBox.ButtonRole.RejectRole)
            stop = box.addButton('Stop and exit',QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(keep)
            box.exec()
            if box.clickedButton()==stop:
                self.closing = True
                self.context.commands.stop()
                if not self.context.commands.worker:
                    self.close()
            return
        self.prefs.setValue('geometry',self.saveGeometry())
        self.prefs.setValue('page_v05',self.nav.currentRow())
        self.prefs.setValue('filters',json.dumps(self.browse.model.filters))
        self.prefs.setValue('view',self.browse.mode)
        for key,page in [('detail',self.detail),('folders',self.folders),('classifiers',self.classifiers)]:
            self.prefs.setValue(f'{key}_split',page.splitter.saveState())
        self.prefs.sync()
        super().closeEvent(event)

