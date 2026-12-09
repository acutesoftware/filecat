import logging
from collections import OrderedDict
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QStyle

from filecat.desktop import browse
from filecat.time_display import modified_time


class CatalogueModel(QAbstractTableModel):
    columns = [('path', 'Path'), ('file_type', 'Type'), ('size_bytes', 'Bytes'),
               ('modified_at', 'Modified'), ('llm_tags_done', 'Analysis'), ('tags', 'Tags')]

    def __init__(self, context):
        super().__init__()
        self.context = context
        self.rows = []
        self.filters = {}
        self.order = 'path'
        self.descending = False
        self.more = True
        self.thumbnails = False
        self.pixmaps = OrderedDict()

    def reset(self, filters=None):
        self.beginResetModel()
        self.rows.clear()
        self.pixmaps.clear()
        if filters is not None:
            self.filters = filters
        self.more = True
        self.endResetModel()
        self.fetchMore()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section][1]

    def canFetchMore(self, parent=QModelIndex()):
        return not parent.isValid() and self.more

    def fetchMore(self, parent=QModelIndex()):
        if not self.canFetchMore(parent):
            return
        start = perf_counter()
        with self.context.open() as db:
            rows = browse(db, self.filters, self.order, self.descending, len(self.rows),
                          include_thumbnail=self.thumbnails)
        logging.getLogger(__name__).debug('Browse fetched %s rows in %.1f ms', len(rows), (perf_counter()-start)*1000)
        self.more = len(rows) == 200
        if rows:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows)+len(rows)-1)
            self.rows.extend(rows)
            self.endInsertRows()

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        if 0 <= column < 5:
            self.order = self.columns[column][0]
            self.descending = order == Qt.SortOrder.DescendingOrder
            self.reset()

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key = self.columns[index.column()][0]
        if role == Qt.ItemDataRole.ToolTipRole:
            return row['path']
        if role == Qt.ItemDataRole.DecorationRole and key == 'path' and self.thumbnails:
            return self.thumbnail(row)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if key == 'modified_at':
            return modified_time(row[key]).strftime('%Y-%m-%d %H:%M:%S %Z')
        if key == 'path' and self.thumbnails:
            return Path(row[key]).name
        if key == 'llm_tags_done':
            return 'Original missing' if not row['is_present'] else (
                'Analysed' if row[key] == 'Y' else 'Needs analysis')
        return row[key]

    def thumbnail(self, row):
        if row['is_present'] and row['file_type'] != 'image':
            return QApplication.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        data = row.get('thumbnail') if row['is_present'] else None
        if data:
            key = row['file_id'], row['file_revision']
            pixmap = self.pixmaps.get(key)
            if pixmap is None:
                pixmap = QPixmap()
                if pixmap.loadFromData(data, 'PNG'):
                    pixmap = pixmap.scaled(128, 128, Qt.AspectRatioMode.KeepAspectRatio)
                self.pixmaps[key] = pixmap
                if len(self.pixmaps) > 256:
                    self.pixmaps.popitem(last=False)
            else:
                self.pixmaps.move_to_end(key)
            if not pixmap.isNull():
                return pixmap
        return QApplication.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)

