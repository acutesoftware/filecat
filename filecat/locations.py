import json
from pathlib import Path

from config import PROD_FOLDER


PROJECT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = Path(PROD_FOLDER) / 'filecat.local.json'


def read_config(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def output_folder(config_path, config):
    value = config.get('output_folder', str(config_path.parent))
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Set output_folder in the JSON configuration')
    path = config_path.parent / value
    if path.drive and not path.is_absolute():
        raise ValueError('Use an absolute drive path for output_folder')
    path = path.resolve()
    if path.is_relative_to(PROJECT):
        raise ValueError('output_folder must be outside the FileCat project')
    path.mkdir(parents=True, exist_ok=True)
    return path


def output_path(folder, name):
    path = (folder / name).resolve()
    if path == folder or not path.is_relative_to(folder) or path.is_relative_to(PROJECT):
        raise ValueError(f'Output path must be inside {folder}: {name}')
    return path
