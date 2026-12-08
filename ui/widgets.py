import json
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QMessageBox, QPushButton, QPlainTextEdit,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)


def open_path(path, folder=False):
    value = Path(path)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(value.parent if folder else value)))


def actions(layout, **callbacks):
    row = QHBoxLayout()
    buttons = {}
    for title, callback in callbacks.items():
        button = QPushButton(title.replace('_', ' '))
        button.clicked.connect(callback)
        row.addWidget(button)
        buttons[title] = button
    row.addStretch()
    layout.addLayout(row)
    return buttons


def show_json(parent, title, data):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    output = QPlainTextEdit(json.dumps(data, indent=2, ensure_ascii=False))
    output.setReadOnly(True)
    layout.addWidget(output)
    dialog.resize(750, 480)
    dialog.exec()


def form_dialog(parent, title, fields, *, accept_text=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QFormLayout(dialog)
    for name, widget in fields:
        layout.addRow(name, widget)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    if accept_text:
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(accept_text)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    if accepted:
        # The caller reads these widgets after this function returns. Release them
        # from the dialog so destroying it doesn't destroy their C++ objects.
        for _, widget in fields:
            layout.removeWidget(widget)
            widget.setParent(None)
    dialog.deleteLater()
    return accepted


class Page(QWidget):
    def __init__(self, context):
        super().__init__()
        self.context = context
        self.layout = QVBoxLayout(self)

    def refresh(self):
        pass

    def error(self, exc):
        QMessageBox.warning(self, 'FileCat', str(exc))

    def task(self, callback, *, label):
        if not self.context.submit(callback, label=label):
            self.error('A FileCat operation is already running.')

    def table(self, columns, layout=None):
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(True)
        (layout or self.layout).addWidget(table)
        return table


def populate(table, rows, columns):
    table.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, key in enumerate(columns):
            table.setItem(i, j, QTableWidgetItem(str(row[key]) if row[key] is not None else ''))

