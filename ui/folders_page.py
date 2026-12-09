import json
import os
from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QLineEdit, QMessageBox, QSpinBox, QSplitter, QVBoxLayout, QWidget
from PySide6.QtCore import Signal

from filecat.catalog import path_key, transaction
from filecat.desktop import Blocked, router
from .widgets import Page, actions, form_dialog, populate


class Folders(Page):
    browse_group = Signal(int)

    def __init__(self, context):
        super().__init__(context)
        self.splitter = QSplitter()
        self.layout.addWidget(self.splitter)
        left, right = QWidget(), QWidget()
        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        l, r = QVBoxLayout(left), QVBoxLayout(right)
        self.groups = self.table(['Folder group','Enabled','Order'], l)
        self.roots = self.table(['Root','Recursive','Local only','Effective route'], r)
        actions(l, New_Group=lambda: self.group(True), Edit_Group=self.group,
                Scan_This_Group=self.scan, View_Files=self.view)
        actions(r, Add_Root=lambda: self.root(True), Edit_Root=self.root, Validate=self.validate)
        self.groups.currentCellChanged.connect(self.refresh_roots)
        self.rows, self.paths = [], []

    def refresh(self):
        index = max(0, self.groups.currentRow())
        self.rows = self.context.query('''SELECT g.*,coalesce(r.local_only,0) AS local_only,r.provider_id
            FROM folder_group g LEFT JOIN folder_group_route r USING(group_id) ORDER BY sort_order,name''')
        populate(self.groups, self.rows, ('name','enabled','sort_order'))
        if self.rows:
            self.groups.selectRow(min(index, len(self.rows)-1))
        self.refresh_roots()

    def selected(self):
        index = self.groups.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def refresh_roots(self, *_):
        group = self.selected()
        self.paths = self.context.query('''SELECT p.*,coalesce(r.local_only,0) AS local_only,r.provider_id
            FROM folder_group_path p LEFT JOIN folder_route r USING(group_id,root_path)
            WHERE p.group_id=? ORDER BY root_path''', (group['group_id'],)) if group else []
        with self.context.open() as db:
            route = router(db, self.context.config)
            for row in self.paths:
                row['route'] = 'Disabled'
                if group['enabled']:
                    try:
                        pid,llm = route({'path':row['root_path']+'example.txt','method':'llm','file_type':'txt'})
                        row['route'] = f"{route.providers[pid][0]} ({'local' if llm.backend=='ollama' else 'cloud'})"
                    except Blocked as exc:
                        row['route'] = str(exc)
        populate(self.roots, self.paths, ('root_path','recursive','local_only','route'))

    def group(self, new=False):
        row = {} if new else self.selected()
        if row is None:
            return
        name = QLineEdit(row.get('name',''))
        enabled = QCheckBox(checked=bool(row.get('enabled',1)))
        order = QSpinBox(minimum=-1000000, maximum=1000000, value=row.get('sort_order',0))
        local = QCheckBox(checked=bool(row.get('local_only',0)))
        provider = self.providers(row.get('provider_id'))
        if form_dialog(self,'Folder group',[('Name',name),('Enabled',enabled),('Sort order',order),
                                           ('Local only',local),('Provider',provider)]):
            values = name.text().strip(), enabled.isChecked(), order.value()
            routing = local.isChecked(), provider.currentData()
            if not values[0]:
                return self.error('Enter a folder group name')
            def save(db,*_):
                with db:
                    if new:
                        gid = db.execute('INSERT INTO folder_group(name,enabled,sort_order) VALUES (?,?,?)', values).lastrowid
                    else:
                        gid = row['group_id']
                        db.execute('UPDATE folder_group SET name=?,enabled=?,sort_order=? WHERE group_id=?',
                                   (*values,gid))
                    db.execute('INSERT OR REPLACE INTO folder_group_route VALUES (?,?,?)',(gid,*routing))
            self.task(save, label=f'Save folder group {values[0]}')

    def providers(self, selected):
        provider = QComboBox()
        provider.addItem('Inherit', None)
        for p in self.context.query('SELECT * FROM llm_provider ORDER BY name'):
            backend = json.loads(p['profile_json'])['backend']
            provider.addItem(f"{p['name']} ({'local' if backend=='ollama' else 'cloud'})",p['provider_id'])
        provider.setCurrentIndex(max(0,provider.findData(selected)))
        return provider

    def root(self, new=False):
        group = self.selected()
        index = self.roots.currentRow()
        if not group or (not new and index<0):
            return
        row = {} if new else self.paths[index]
        path = QLineEdit(row.get('root_path',''))
        chooser = QWidget()
        layout = QVBoxLayout(chooser)
        layout.setContentsMargins(0,0,0,0)
        layout.addWidget(path)
        def pick():
            selected = QFileDialog.getExistingDirectory(self, 'Browse for folder', path.text())
            if selected:
                path.setText(selected)
        actions(layout, Browse_for_Folder=pick)
        recursive = QCheckBox(checked=bool(row.get('recursive',1)))
        local = QCheckBox(checked=bool(row.get('local_only',0)))
        provider = self.providers(row.get('provider_id'))
        if form_dialog(self,'Folder root',[('Path',chooser),('Recursive',recursive),('Local only',local),('Provider',provider)]):
            if not Path(path.text().strip()).is_absolute():
                return self.error('Enter an absolute folder path')
            root = path_key(path.text().strip()).rstrip('/')+'/'
            gid, recurse, local_only, pid = group['group_id'],recursive.isChecked(),local.isChecked(),provider.currentData()
            def save(db,*_):
                with transaction(db):
                    if not new:
                        db.execute('DELETE FROM folder_group_path WHERE group_id=? AND root_path=?',
                                   (gid,row['root_path']))
                    db.execute('INSERT INTO folder_group_path VALUES (?,?,?)',(gid,root,recurse))
                    db.execute('INSERT INTO folder_route VALUES (?,?,?,?)',(gid,root,local_only,pid))
            self.task(save, label=f"Save root for {group['name']}")

    def validate(self):
        paths = list(self.paths)
        def check(db, cancel, emit):
            report = []
            routing = router(db,self.context.config)
            for row in paths:
                root = row['root_path']
                try:
                    with os.scandir(root):
                        pass
                except OSError:
                    report.append(f'{root} — missing or inaccessible')
                overlaps = [p['root_path'] for p in routing.policy_roots if
                            (p['group_id'],p['root_path']) != (row['group_id'],root)
                            and (root.startswith(p['root_path']) or p['root_path'].startswith(root))]
                if overlaps:
                    report.append(f'{root} — overlaps {", ".join(overlaps)}')
                for kind in ('txt','image'):
                    try:
                        routing({'path':root+'example','file_type':kind,'method':'llm'})
                    except Blocked as exc:
                        report.append(f'{root} — {kind}: {exc}')
            return '\n'.join(report) or 'Folder validation passed'
        self.task(check, label='Validate folder roots')

    def scan(self):
        row = self.selected()
        if row and row['enabled']:
            self.task(self.context.operation('scan',{'groups':[row['group_id']]}), label=f"Scan {row['name']}")

    def view(self):
        row = self.selected()
        if row:
            self.browse_group.emit(row['group_id'])

