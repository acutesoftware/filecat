import json

from jsonschema import Draft202012Validator
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLineEdit, QMessageBox,
                               QPlainTextEdit, QSplitter, QVBoxLayout, QWidget)

from filecat.backends import execute
from filecat.catalog import encode, initial_versions, resolve_tag, transaction
from filecat.desktop import router, settings
from filecat.images import image_sizes
from filecat.runner import Cancelled, check_image_preview, verify_file
from .file_detail_page import choose_provider
from .widgets import Page, actions, form_dialog, populate, show_json


def save_version(db, draft, classifier_id):
    with transaction(db):
        if classifier_id is None:
            classifier_id = db.execute('INSERT INTO classifier(name,method,enabled) VALUES (?,?,0)',
                                       (draft['name'],draft['method'])).lastrowid
        version = db.execute('SELECT coalesce(max(version_no),0)+1 FROM classifier_version WHERE classifier_id=?',
                             (classifier_id,)).fetchone()[0]
        version_id = db.execute('''INSERT INTO classifier_version(classifier_id,version_no,prompt_or_handler,
            output_schema_json) VALUES (?,?,?,?)''',
            (classifier_id,version,draft['body'],encode(draft['schema']))).lastrowid
        db.execute('INSERT INTO setting VALUES (?,?)',(f'classifier_draft:{version_id}',encode(draft)))


def activate_version(db, classifier_id, version_id):
    with transaction(db):
        before = initial_versions(db)
        draft = db.execute('SELECT value_json FROM setting WHERE key=?',(f'classifier_draft:{version_id}',)).fetchone()
        if draft:
            d = json.loads(draft[0])
            db.execute('UPDATE classifier SET name=?,method=?,enabled=? WHERE classifier_id=?',
                       (d['name'],d['method'],d['enabled'],classifier_id))
            db.execute('DELETE FROM file_type_classifier WHERE classifier_id=?',(classifier_id,))
            db.execute('DELETE FROM classifier_required_tag WHERE classifier_id=?',(classifier_id,))
            db.executemany('INSERT INTO file_type_classifier VALUES (?,?,?)',
                           ((kind,classifier_id,d['initial']) for kind in d['types']))
            db.executemany('INSERT OR IGNORE INTO classifier_required_tag VALUES (?,?)',
                           ((classifier_id,resolve_tag(db,t,create=True)) for t in d['tags']))
        db.execute('UPDATE classifier SET current_version_id=? WHERE classifier_id=?',(version_id,classifier_id))
        after = initial_versions(db)
        kinds = db.execute('SELECT DISTINCT file_type FROM file').fetchall()
        db.executemany("UPDATE file SET llm_tags_done='N' WHERE file_type=?", (
            (kind,) for kind, in kinds if before.get(kind,before.get('*')) != after.get(kind,after.get('*'))))


class Classifiers(Page):
    def __init__(self, context):
        super().__init__(context)
        self.splitter = QSplitter()
        self.layout.addWidget(self.splitter)
        left, right = QWidget(), QWidget()
        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        l, r = QVBoxLayout(left), QVBoxLayout(right)
        self.list = self.table(['Classifier','Method','Version','Types','Required','Enabled','Eligible'],l)
        actions(l, New=self.new)
        form = QFormLayout()
        r.addLayout(form)
        self.name, self.types, self.required = QLineEdit(), QLineEdit(), QLineEdit()
        self.method, self.versions = QComboBox(), QComboBox()
        self.method.addItems(['llm','python','rule'])
        self.enabled, self.initial = QCheckBox(), QCheckBox()
        self.body,self.schema = QPlainTextEdit(),QPlainTextEdit()
        for name,widget in (('Version',self.versions),('Name',self.name),('Method',self.method),('File types',self.types),
                            ('Required tags',self.required),('Enabled',self.enabled),('Initial tagger',self.initial),
                            ('Prompt / handler',self.body),('Output schema',self.schema)):
            form.addRow(name,widget)
        buttons = actions(r,Save_Version=self.save, Activate_Version=self.activate, Test_Draft=self.test)
        self.save_button = buttons['Save_Version']
        self.rows = []
        self.classifier_id = None
        self.list.currentCellChanged.connect(self.select)
        self.versions.currentIndexChanged.connect(self.load_version)
        for edit in (self.body,self.schema,self.name,self.types,self.required):
            edit.textChanged.connect(self.validate)
        self.method.currentIndexChanged.connect(self.validate)
        self.initial.toggled.connect(self.validate)
        self.new()

    def new(self):
        self.list.clearSelection()
        self.classifier_id = None
        self.versions.clear()
        self.name.clear()
        self.types.setText('*')
        self.required.clear()
        self.enabled.setChecked(True)
        self.initial.setChecked(False)
        self.method.setCurrentIndex(0)
        self.body.clear()
        self.schema.setPlainText('{}')

    def refresh(self):
        self.rows = self.context.query('''SELECT c.*,v.version_no,
            (SELECT group_concat(file_type) FROM file_type_classifier m WHERE m.classifier_id=c.classifier_id) AS types,
            (SELECT max(is_initial_tagger) FROM file_type_classifier m WHERE m.classifier_id=c.classifier_id) AS initial,
            (SELECT group_concat(tag_key) FROM classifier_required_tag r JOIN tag USING(tag_id)
                WHERE r.classifier_id=c.classifier_id) AS tags,
            (SELECT count(*) FROM eligible_classifier e WHERE e.classifier_id=c.classifier_id) AS eligible
            FROM classifier c LEFT JOIN classifier_version v ON v.classifier_version_id=c.current_version_id ORDER BY name''')
        populate(self.list,self.rows,('name','method','version_no','types','tags','enabled','eligible'))
        for index,row in enumerate(self.rows):
            if row['classifier_id']==self.classifier_id or (self.classifier_id is None and row['name']==self.name.text()):
                self.list.selectRow(index)
                self.select()
                break

    def select(self,*_):
        index = self.list.currentRow()
        if not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        self.classifier_id = row['classifier_id']
        self.versions.blockSignals(True)
        self.versions.clear()
        for version in self.context.query('SELECT * FROM classifier_version WHERE classifier_id=? ORDER BY version_no DESC',
                                          (self.classifier_id,)):
            active = version['classifier_version_id']==row['current_version_id']
            self.versions.addItem(f"{version['version_no']}" + (' (active)' if active else ''),version)
        self.versions.blockSignals(False)
        self.load_version()

    def load_version(self,*_):
        version = self.versions.currentData()
        if not version:
            return
        row = next(r for r in self.rows if r['classifier_id']==self.classifier_id)
        key = f"classifier_draft:{version['classifier_version_id']}"
        stored = self.context.query('SELECT value_json FROM setting WHERE key=?',(key,))
        draft = json.loads(stored[0]['value_json']) if stored else {
            **row, 'types':(row['types'] or '*').split(','), 'tags':(row['tags'] or '').split(',')}
        self.name.setText(draft['name'])
        self.method.setCurrentText(draft['method'])
        self.types.setText(', '.join(draft['types']))
        self.required.setText(', '.join(draft['tags']))
        self.enabled.setChecked(bool(draft['enabled']))
        self.initial.setChecked(bool(draft['initial']))
        self.body.setPlainText(version['prompt_or_handler'])
        self.schema.setPlainText(json.dumps(json.loads(version['output_schema_json']),indent=2))

    def draft(self):
        schema = json.loads(self.schema.toPlainText())
        Draft202012Validator.check_schema(schema)
        body = self.body.toPlainText().strip()
        name = self.name.text().strip()
        types = list(dict.fromkeys(x.strip().lower() for x in self.types.text().split(',') if x.strip()))
        tags = [x.strip() for x in self.required.text().split(',') if x.strip()]
        method = self.method.currentText()
        if not (name and types and body) or (self.initial.isChecked() and tags):
            raise ValueError('Enter a name, types and prompt. Initial taggers cannot require tags.')
        if method == 'rule':
            Draft202012Validator(schema).validate(json.loads(body))
        if method == 'python' and (':' not in body or len(body.split(':'))!=2):
            raise ValueError('Python handlers use module:function')
        return dict(name=name,method=method,types=types,tags=tags,initial=self.initial.isChecked(),
                    enabled=self.enabled.isChecked(),body=body,schema=schema)

    def validate(self,*_):
        try:
            self.draft()
            self.save_button.setEnabled(True)
        except Exception:
            self.save_button.setEnabled(False)

    def save(self):
        draft, cid = self.draft(), self.classifier_id
        self.task(lambda db,*_: save_version(db,draft,cid), label=f"Save version of {draft['name']}")

    def activate(self):
        version = self.versions.currentData()
        if not version:
            return
        cid, vid = self.classifier_id, version['classifier_version_id']
        # Preview exact eligibility against the same transaction rules, using an isolated in-memory copy.
        import sqlite3
        from contextlib import closing
        with self.context.open() as db, closing(sqlite3.connect(':memory:')) as preview:
            db.backup(preview)
            activate_version(preview,cid,vid)
            count = preview.execute('SELECT count(*) FROM pending_classifier WHERE classifier_id=?',(cid,)).fetchone()[0]
        if QMessageBox.question(self,'Activate classifier version',
                                f'Activate version {version["version_no"]}? {count} files would be pending.') == QMessageBox.StandardButton.Yes:
            self.task(lambda db,*_: activate_version(db,cid,vid), label=f'Activate classifier version {version["version_no"]}')

    def test(self):
        try:
            draft = self.draft()
        except Exception as exc:
            return self.error(exc)
        ids = QLineEdit()
        ids.setPlaceholderText('File IDs from File Details, separated by commas')
        if not form_dialog(self,'Test draft',[('Up to five catalogue file IDs',ids)]):
            return
        try:
            file_ids = list(dict.fromkeys(int(part.strip()) for part in ids.text().split(',')))
            if not 1 <= len(file_ids) <= 5:
                raise ValueError()
        except ValueError:
            return self.error('Enter one to five catalogue file IDs.')
        provider = choose_provider(self,self.context) if draft['method']=='llm' else None
        if draft['method']=='llm' and provider is None:
            return
        def command(db,cancel,emit):
            results = []
            routing = router(db,self.context.config,provider)
            def check():
                if cancel.is_set():
                    raise Cancelled()
            for file_id in file_ids:
                check()
                row = db.execute('SELECT * FROM file WHERE file_id=? AND is_present',(file_id,)).fetchone()
                if not row:
                    results.append({'file_id':file_id,'error':'File is missing'})
                    continue
                job = dict(row,method=draft['method'],prompt_or_handler=draft['body'],
                           output_schema_json=encode(draft['schema']),check_time=check)
                try:
                    verify_file(job)
                    _,llm = routing(job)
                    if job['method'] == 'llm' and job['file_type'] == 'image':
                        check_image_preview(job, self.context.work_folder, image_sizes(settings(db).get('image_sizes', {})).initial)
                    result = execute(job,180,output_dir=self.context.work_folder,llm=llm)
                    errors = [f'Invalid at {list(error.path)}' for error in
                              Draft202012Validator(draft['schema']).iter_errors(result.value)]
                    results.append({'file_id':file_id,'raw':result.raw or encode(result.value),
                                    'parsed':result.value,'validation':errors})
                except Cancelled:
                    raise
                except Exception as exc:
                    results.append({'file_id':file_id,'error':str(exc) if type(exc) is ValueError else type(exc).__name__})
            return {'draft_results':results}
        self.task(command, label=f"Test draft of {draft['name']}")

