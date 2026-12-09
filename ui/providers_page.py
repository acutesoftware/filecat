import json

from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QSpinBox

from filecat.catalog import encode
from filecat.desktop import probe, provider_settings
from filecat.runner import Cancelled
from .widgets import Page, actions, form_dialog, populate


class Providers(Page):
    def __init__(self, context):
        super().__init__(context)
        self.list = self.table(['Name', 'Backend', 'Route', 'Model', 'Vision', 'Enabled'])
        actions(self.layout, New=lambda: self.edit(True), Edit=self.edit,
                Test_Text=lambda: self.test(False), Test_Image=lambda: self.test(True))
        self.rows = []

    def refresh(self):
        self.rows = self.context.query('SELECT * FROM llm_provider ORDER BY name')
        for row in self.rows:
            row.update(json.loads(row['profile_json']))
            row.setdefault('model', None)
            row.setdefault('vision', True)
            row['route'] = 'Local' if row['backend'] == 'ollama' else 'Cloud'
        populate(self.list, self.rows, ('name','backend','route','model','vision','enabled'))

    def selected(self):
        index = self.list.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def edit(self, new=False):
        row = {} if new else self.selected()
        if row is None:
            return
        name = QLineEdit(row.get('name', ''))
        backend = QComboBox()
        backend.addItems(['ollama','codex'])
        backend.setCurrentText(row.get('backend', 'ollama'))
        model = QLineEdit(row.get('model') or '')
        url = QLineEdit(row.get('ollama_url', ''))
        url.setPlaceholderText('http://127.0.0.1:11434')
        exe = QLineEdit(row.get('codex_exe_path') or '')
        vision = QCheckBox(checked=row.get('vision', True))
        enabled = QCheckBox(checked=bool(row.get('enabled', 1)))
        ctx = QSpinBox(maximum=1000000)
        ctx.setValue(row.get('num_ctx') or 0)
        if form_dialog(self, 'Provider profile', [('Name',name),('Backend',backend),('Model',model),
                       ('Ollama URL',url),('Codex executable',exe),('Image support',vision),
                       ('Context size',ctx),('Enabled',enabled)]):
            profile = {'backend': backend.currentText(), 'model': model.text().strip() or None,
                       'vision': vision.isChecked()}
            for key, field in [('ollama_url',url),('codex_exe_path',exe)]:
                if field.text().strip():
                    profile[key] = field.text().strip()
            if ctx.value():
                profile['num_ctx'] = ctx.value()
            value = name.text().strip()
            active = enabled.isChecked()
            try:
                if not value:
                    raise ValueError('Enter a provider name')
                provider_settings(self.context.config, value, profile)
            except ValueError as exc:
                return self.error(exc)
            def save(db, *_):
                with db:
                    if new:
                        db.execute('INSERT INTO llm_provider(name,profile_json,enabled) VALUES (?,?,?)',
                                   (value,encode(profile),active))
                    else:
                        db.execute('UPDATE llm_provider SET name=?,profile_json=?,enabled=? WHERE provider_id=?',
                                   (value,encode(profile),active,row['provider_id']))
                        if not active:
                            db.execute("UPDATE setting SET value_json='null' WHERE key='default_provider' AND value_json=?",
                                       (str(row['provider_id']),))
            self.task(save, label=f'Save provider {value}')

    def test(self, image):
        row = self.selected()
        if row:
            def command(db, cancel, emit):
                def check():
                    if cancel.is_set():
                        raise Cancelled()
                return probe(self.context.config, row['name'], json.loads(row['profile_json']), image,
                             self.context.folder, check)
            kind = 'image' if image else 'text'
            self.task(command, label=f"Test {row['name']} with {kind}")

