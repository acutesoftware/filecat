from PySide6.QtWidgets import QInputDialog, QMessageBox

from filecat.catalog import tag_key, transaction
from filecat.desktop import merge_tags
from .widgets import Page, actions, populate

from PySide6.QtCore import Signal


class Tags(Page):
    browse_tag = Signal(str)

    def __init__(self, context):
        super().__init__(context)
        self.list = self.table(['Name','Files','Aliases','Manual','Automatic','Classifiers'])
        actions(self.layout, Rename=self.rename, Add_Alias=lambda: self.alias(True), Remove_Alias=self.alias,
                View_Files=self.view, Merge=self.merge, Delete_Unused=self.delete)
        self.rows = []

    def refresh(self):
        self.rows = self.context.query('''SELECT t.*,
            (SELECT count(*) FROM effective_file_tag e WHERE e.tag_id=t.tag_id) AS files,
            (SELECT group_concat(alias_key, ', ') FROM tag_alias a WHERE a.tag_id=t.tag_id) AS aliases,
            (SELECT count(*) FROM file_tag f WHERE f.tag_id=t.tag_id AND source='manual') AS manual,
            (SELECT count(*) FROM effective_file_tag e JOIN file_tag f USING(file_id,tag_id)
             WHERE e.tag_id=t.tag_id AND f.source='llm' AND NOT EXISTS(SELECT 1 FROM file_tag m
             WHERE m.file_id=e.file_id AND m.tag_id=e.tag_id AND m.source='manual')) AS automatic,
            (SELECT group_concat(name, ', ') FROM classifier_required_tag r JOIN classifier USING(classifier_id)
             WHERE r.tag_id=t.tag_id) AS classifiers FROM tag t ORDER BY display_name''')
        populate(self.list,self.rows,('display_name','files','aliases','manual','automatic','classifiers'))

    def selected(self):
        index = self.list.currentRow()
        return self.rows[index] if index >= 0 else None

    def change(self, sql, args):
        def command(db,*_):
            with db:
                db.execute(sql,args)
        self.task(command, label='Rename tag')

    def rename(self):
        row = self.selected()
        if row:
            name,ok = QInputDialog.getText(self,'Rename tag','Display name',text=row['display_name'])
            if ok and name.strip():
                self.change('UPDATE tag SET display_name=? WHERE tag_id=?',(name.strip(),row['tag_id']))

    def alias(self, add=False):
        row = self.selected()
        if not row:
            return
        if add:
            name,ok = QInputDialog.getText(self,'Add alias','Alias')
        else:
            aliases = self.context.query('SELECT alias_key FROM tag_alias WHERE tag_id=?',(row['tag_id'],))
            if not aliases:
                return
            name,ok = QInputDialog.getItem(self,'Remove alias','Alias',[a['alias_key'] for a in aliases],editable=False)
        if not ok:
            return
        def command(db,*_):
            key = tag_key(name)
            with transaction(db):
                if add:
                    if db.execute('SELECT 1 FROM tag WHERE tag_key=?',(key,)).fetchone():
                        raise ValueError('Alias is already a canonical tag')
                    db.execute('INSERT INTO tag_alias VALUES (?,?)',(key,row['tag_id']))
                else:
                    db.execute('DELETE FROM tag_alias WHERE alias_key=? AND tag_id=?',(key,row['tag_id']))
        self.task(command, label='Add tag alias' if add else 'Remove tag alias')

    def view(self):
        row = self.selected()
        if row:
            self.browse_tag.emit(row['tag_key'])

    def merge(self):
        row = self.selected()
        if not row:
            return
        targets = {f"{t['display_name']} ({t['tag_key']})":t for t in self.rows if t != row}
        if not targets:
            return
        name,ok = QInputDialog.getItem(self,'Merge tags','Keep tag',list(targets),editable=False)
        if ok:
            target = targets[name]
            if QMessageBox.question(self,'Confirm merge',
                    f"Merge {row['display_name']} ({row['files']} current files) into {name} "
                    f"({target['files']} current files)?") == QMessageBox.StandardButton.Yes:
                self.task(lambda db,*_: merge_tags(db,row['tag_id'],target['tag_id']), label='Merge tags')

    def delete(self):
        row = self.selected()
        if row:
            def command(db,*_):
                with transaction(db):
                    tid = row['tag_id']
                    for table in ('file_tag','classifier_required_tag','tag_alias'):
                        if db.execute(f'SELECT 1 FROM {table} WHERE tag_id=?',(tid,)).fetchone():
                            raise ValueError('Tag is still in use')
                    db.execute('DELETE FROM tag WHERE tag_id=?',(tid,))
            self.task(command, label='Delete unused tag')

