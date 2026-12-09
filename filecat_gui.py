import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from filecat.catalog import SCHEMA_VERSION, connect
from filecat.configuration import initialize_configuration
from filecat.locations import DEFAULT_CONFIG, catalog_assets_folder, output_folder, output_path, read_config
from filecat.time_display import configure_logging
from ui.context import Context
from ui.main_window import MainWindow
from ui.workers import Commands


def main(argv=None):
    parser = argparse.ArgumentParser(description='Open the FileCat desktop interface')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--db', default='filecat.sqlite3')
    args = parser.parse_args(argv)
    app = QApplication.instance() or QApplication([])
    try:
        config_path = args.config.resolve()
        config = read_config(config_path) if config_path.is_file() else {}
        folder = output_folder(config_path,config)
        path = output_path(folder,args.db)
        log = output_path(folder,'filecat.log')
        if path == log:
            raise ValueError('SQLite database and log paths must differ')
        path.parent.mkdir(parents=True,exist_ok=True)
        configure_logging(log)
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                version = db.execute('PRAGMA user_version').fetchone()[0]
            if version < SCHEMA_VERSION and QMessageBox.question(None,'Upgrade FileCat catalog',
                    f'Upgrade {path.name} from schema {version} to {SCHEMA_VERSION}?') != QMessageBox.StandardButton.Yes:
                return 1
        with closing(connect(path)) as db:
            initialize_configuration(db,config_path,config)
        context = Context(path,{},folder,Commands(),config_path,catalog_assets_folder(folder,path))
        window = MainWindow(context)
        window.show()
        return app.exec()
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        QMessageBox.critical(None,'FileCat startup',str(exc))
        return 1


if __name__=='__main__':
    raise SystemExit(main())

