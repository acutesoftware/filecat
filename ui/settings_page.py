from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QSpinBox

from filecat.desktop import settings, write_settings
from filecat.images import image_sizes
from .widgets import Page, actions


class Settings(Page):
    def __init__(self, context):
        super().__init__(context)
        form = QFormLayout()
        self.layout.addLayout(form)
        self.provider = QComboBox()
        self.view = QComboBox()
        self.view.addItems(['table','thumbnails'])
        self.minutes = QSpinBox(minimum=1, maximum=1440)
        self.preview = QSpinBox(minimum=100, maximum=1000000)
        self.sizes = {key: QLineEdit() for key in ('IMAGE_SIZE_INITIAL','IMAGE_SIZE_THUMBNAIL')}
        for name, widget in [('Database',QLabel(str(context.path))),('Default provider',self.provider),
                             ('Default run minutes',self.minutes),('Default Browse view',self.view),
                             ('Document preview characters',self.preview),
                             ('Model preview bounds', self.sizes['IMAGE_SIZE_INITIAL']),
                             ('Thumbnail bounds', self.sizes['IMAGE_SIZE_THUMBNAIL'])]:
            form.addRow(name, widget)
        actions(self.layout, Save_Settings=self.save)
        self.layout.addStretch()

    def refresh(self):
        with self.context.open() as db:
            prefs = settings(db)
        self.provider.clear()
        self.provider.addItem('No default provider', None)
        for row in self.context.query('SELECT provider_id,name FROM llm_provider WHERE enabled ORDER BY name'):
            self.provider.addItem(row['name'], row['provider_id'])
        self.provider.setCurrentIndex(max(0, self.provider.findData(prefs.get('default_provider'))))
        self.view.setCurrentText(prefs.get('view','table'))
        self.minutes.setValue(prefs.get('minutes',60))
        self.preview.setValue(prefs.get('preview_chars',8000))
        sizes = image_sizes(prefs.get('image_sizes', {}))
        for edit, dim in zip(self.sizes.values(), (sizes.initial,sizes.thumbnail)):
            edit.setText(f'{dim[0]}x{dim[1]}')

    def save(self):
        sizes = {key:edit.text().strip() for key,edit in self.sizes.items()}
        try:
            image_sizes(sizes)
        except ValueError as exc:
            return self.error(exc)
        values = {'default_provider': self.provider.currentData(), 'view':self.view.currentText(),
                  'minutes':self.minutes.value(),
                  'preview_chars':self.preview.value(),'image_sizes':sizes}
        self.task(lambda db,*_: write_settings(db, values), label='Save settings')

