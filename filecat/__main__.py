import argparse
import json
import math
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from jsonschema.exceptions import SchemaError, ValidationError

from .backends import llm_settings
from .catalog import configure, connect, groups, path_key, resolve_tag, scan, transaction
from .desktop import effective_config, router
from .images import image_sizes
from .locations import DEFAULT_CONFIG, PROJECT, output_folder, output_path, read_config
from .runner import run, run_command
from .time_display import cli_times, configure_logging


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('must be a positive finite number')
    return number


def parser():
    cli = argparse.ArgumentParser(description='Inventory and classify local files with SQLite.')
    cli.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help='JSON configuration for this command')
    cli.add_argument('--db', default='filecat.sqlite3', help='SQLite path inside the configured output folder')
    commands = cli.add_subparsers(dest='command', required=True)
    config = commands.add_parser('configure', help='Apply a JSON configuration snapshot')
    config.add_argument('snapshot', type=Path, nargs='?')
    scan_parser = commands.add_parser('scan', help='Refresh file inventory')
    nightly = commands.add_parser('run', help='Scan and run pending classifiers')
    for command in (scan_parser, nightly):
        command.add_argument('--group', action='append', default=[], help='Select a folder group (repeatable)')
    nightly.add_argument('--seconds', type=positive_seconds, default=3600)
    nightly.add_argument('--attempt-timeout', type=positive_seconds, default=180)
    nightly.add_argument('--batch-size', type=int, default=5)
    nightly.add_argument('--llm', help='LLM profile from the JSON config')
    nightly.add_argument('--model', help='Override the selected profile model for this run')
    nightly.add_argument('--no-scan', action='store_true')
    nightly.add_argument('--reclassify', action='store_true', help='Rerun initial tagging for completed files in the selected groups')
    find = commands.add_parser('search', help='List present files with all requested effective tags')
    find.add_argument('--tag', action='append', default=[])
    tag = commands.add_parser('tag', help='Manually assign, exclude, or clear a tag')
    tag.add_argument('action', choices=('add', 'exclude', 'clear'))
    tag.add_argument('path')
    tag.add_argument('name')
    outputs = commands.add_parser('outputs', help='List current eligible classifier results')
    outputs.add_argument('--path')
    outputs.add_argument('--classifier')
    commands.add_parser('runs', help='List nightly run summaries')
    commands.add_parser('job', help='Run an enabled saved job').add_argument('id', type=int)
    test = commands.add_parser('test', help='Run the repository tests and save a report')
    test.add_argument('--live-ollama', action='store_true', help='Also classify a synthetic image with local Ollama')
    test.add_argument('--llm', help='Ollama profile for the live test (defaults to the configured profile)')
    return cli


def edit_tag(db, action, path, name):
    with transaction(db):
        row = db.execute('SELECT file_id FROM file WHERE path = ?', (path_key(path),)).fetchone()
        if row is None:
            raise ValueError(f'File has not been scanned: {path}')
        tag_id = resolve_tag(db, name, create=action != 'clear')
        key = row['file_id'], tag_id
        if action == 'clear':
            db.execute("DELETE FROM file_tag WHERE file_id = ? AND tag_id = ? AND source = 'manual'", key)
        else:
            db.execute('''INSERT INTO file_tag VALUES (?, ?, 'manual', ?)
                ON CONFLICT (file_id, tag_id, source) DO UPDATE SET state = excluded.state''',
                (*key, 'present' if action == 'add' else 'excluded'))


def search(db, names):
    tags = {resolve_tag(db, name) for name in names}
    if None in tags:
        return []
    return [dict(row) for row in db.execute('''SELECT f.file_id, f.path, f.file_type, f.size_bytes,
        f.modified_at, f.file_revision, f.llm_tags_done, f.last_seen_at, f.is_present,
        (SELECT json_group_array(tag_key) FROM effective_file_tag e JOIN tag USING (tag_id)
         WHERE e.file_id = f.file_id) AS tags
        FROM file f WHERE f.is_present = 1 AND NOT EXISTS (
            SELECT 1 FROM json_each(?) wanted WHERE NOT EXISTS (
                SELECT 1 FROM effective_file_tag e WHERE e.file_id = f.file_id AND e.tag_id = wanted.value))
        ORDER BY f.path''', (json.dumps(sorted(tags)),))]


def run_tests(folder, live_config=None, profile_name=None):
    test_dir = output_path(folder, 'tests')
    test_dir.mkdir(exist_ok=True)
    env = dict(os.environ, FILECAT_TEST_OUTPUT=str(test_dir))
    if live_config is not None:
        env['FILECAT_LIVE_OLLAMA'] = json.dumps([str(live_config), profile_name])
    else:
        env.pop('FILECAT_LIVE_OLLAMA', None)
    with NamedTemporaryFile(dir=test_dir, prefix='test-results-', suffix='.log', delete=False) as report:
        result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                                cwd=PROJECT, env=env, stdout=report, stderr=subprocess.STDOUT, check=False)
    print(json.dumps({'test_report': report.name, 'passed': result.returncode == 0}, indent=2))
    return result.returncode


def dispatch(db, args, config_path, config, folder):
    if args.command == 'configure':
        image_sizes(config)
        configure(db, config_path, config)
        return {'configured': str(config_path)}
    if args.command == 'scan':
        images = image_sizes(effective_config(db, config))
        configure(db, config_path, config, if_unconfigured=True)
        return {'file_observations': scan(db, groups(db, args.group), output_dir=folder,
                                          thumbnail_size=images.thumbnail)}
    if args.command == 'run':
        if args.batch_size < 1:
            raise ValueError('Batch size must be positive')
        llm = llm_settings(config, args.llm, args.model)
        images = image_sizes(effective_config(db, config))
        configure(db, config_path, config, if_unconfigured=True)
        route = None
        if db.execute('SELECT 1 FROM llm_provider LIMIT 1').fetchone():
            override = None
            if args.llm or args.model:
                from .desktop import seed_providers
                seed_providers(db, config)
                name = args.llm or config.get('llm',{}).get('default','qwen3.5:9b')
                row = db.execute('SELECT provider_id FROM llm_provider WHERE name=?',(name,)).fetchone()
                override = row[0] if row else None
            route = router(db,config,override,model=args.model)
        return run(db, groups(db, args.group), args.seconds, args.attempt_timeout,
                   args.batch_size, scan_first=not args.no_scan, output_dir=folder, llm=llm,
                   reclassify=args.reclassify, images=images, route=route)
    if args.command == 'job':
        row = db.execute('SELECT * FROM saved_job WHERE saved_job_id=? AND enabled',(args.id,)).fetchone()
        if row is None:
            raise ValueError('Saved job is missing or disabled')
        return run_command(db,config,folder,row['command_name'],json.loads(row['parameters_json']))
    if args.command == 'tag':
        edit_tag(db, args.action, args.path, args.name)
        return {'action': args.action, 'path': args.path, 'tag': args.name}
    if args.command == 'search':
        records = search(db, args.tag)
        for record in records:
            record['tags'] = sorted(json.loads(record['tags']))
        return records
    if args.command == 'outputs':
        path = path_key(args.path) if args.path else None
        rows = db.execute('''SELECT f.path, o.* FROM current_classifier_output o JOIN file f USING (file_id)
            WHERE (? IS NULL OR f.path = ?) AND (? IS NULL OR o.classifier_name = ?)
            ORDER BY f.path, o.classifier_name''', (path, path, args.classifier, args.classifier))
        return [dict(row, output=json.loads(row['output_json'])) for row in rows]
    return [dict(row) for row in db.execute('SELECT * FROM classification_run ORDER BY run_id DESC')]


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        config_path = (getattr(args, 'snapshot', None) or args.config).absolute()
        config = read_config(config_path)
        folder = output_folder(config_path, config)
        if args.command == 'test':
            if args.llm and not args.live_ollama:
                raise ValueError('test --llm requires --live-ollama')
            return run_tests(folder, config_path if args.live_ollama else None, args.llm)
        db_path = output_path(folder, args.db)
        log_path = output_path(folder, 'filecat.log')
        if db_path == log_path:
            raise ValueError('SQLite database and log paths must differ')
        db_path.parent.mkdir(parents=True, exist_ok=True)
        configure_logging(log_path, console=True)
        with closing(connect(db_path)) as db:
            result = dispatch(db, args, config_path, config, folder)
        print(json.dumps(cli_times(result), indent=2))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, SchemaError, ValidationError) as exc:
        cli.exit(1, f'filecat: {exc}\n')
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
