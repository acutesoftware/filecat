"""Explicit import/export of live SQLite settings."""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .catalog import configure, encode, path_key, prepare_database, transaction
from .desktop import provider_settings, settings
from .images import image_sizes


CONFIG_KEYS = ('IMAGE_SIZE_INITIAL', 'IMAGE_SIZE_THUMBNAIL')


def provider_snapshot(config):
    llm = config.get('llm', {})
    profiles = llm.get('profiles', {'qwen3.5:9b': {'backend': 'ollama', 'model': 'qwen3.5:9b'}})
    result = {}
    for name, profile in profiles.items():
        profile = profile.copy()
        enabled = profile.pop('enabled', True)
        if type(enabled) is not bool:
            raise ValueError(f'{name}: enabled must be true or false')
        if profile.get('backend') == 'ollama':
            profile.setdefault('ollama_url', llm.get('ollama_url', 'http://127.0.0.1:11434'))
        if profile.get('backend') == 'codex' and config.get('CODEX_EXE_PATH'):
            profile.setdefault('codex_exe_path', config['CODEX_EXE_PATH'])
        provider_settings({}, name, profile)
        result[name] = dict(profile, enabled=enabled)
    local = [name for name, profile in result.items() if profile['enabled'] and profile['backend'] == 'ollama']
    default = llm.get('default', 'qwen3.5:9b' if 'qwen3.5:9b' in local else next(iter(local), None))
    if default is not None and (default not in result or not result[default]['enabled']):
        raise ValueError('The default provider must be enabled')
    return result, default


def save_settings(db, values):
    db.executemany('INSERT OR REPLACE INTO setting VALUES (?,?)', ((key, encode(value)) for key, value in values.items()))


def seed_runtime(db, seed, *, preserve=False):
    if preserve and db.execute('SELECT 1 FROM llm_provider').fetchone():
        # Preserve GUI-edited profiles. Copy formerly installation-wide defaults once.
        legacy = seed.get('llm', {})
        default = legacy.get('default', 'qwen3.5:9b')
        for pid, name, raw in db.execute('SELECT provider_id,name,profile_json FROM llm_provider').fetchall():
            profile = json.loads(raw)
            if profile['backend'] == 'ollama' and legacy.get('ollama_url'):
                profile.setdefault('ollama_url', legacy['ollama_url'])
            if profile['backend'] == 'codex' and seed.get('CODEX_EXE_PATH'):
                profile.setdefault('codex_exe_path', seed['CODEX_EXE_PATH'])
            db.execute('UPDATE llm_provider SET profile_json=? WHERE provider_id=?', (encode(profile), pid))
    else:
        providers, default = provider_snapshot(seed)
        for name, profile in providers.items():
            enabled = profile.pop('enabled')
            db.execute('''INSERT INTO llm_provider(name,profile_json,enabled) VALUES (?,?,?)
                ON CONFLICT(name) DO UPDATE SET profile_json=excluded.profile_json,enabled=excluded.enabled''',
                (name, encode(profile), enabled))
    default_row = db.execute('SELECT provider_id FROM llm_provider WHERE name=? AND enabled', (default,)).fetchone()
    if default_row is None and preserve:
        default_row = db.execute("""SELECT provider_id FROM llm_provider
                                    WHERE enabled AND json_extract(profile_json,'$.backend')='ollama'
                                    ORDER BY provider_id LIMIT 1""").fetchone()
    current = settings(db)
    prefs = seed.get('settings', {})
    allowed = {'minutes', 'view', 'preview_chars'}
    if set(prefs) - allowed:
        raise ValueError('Unknown operational setting in snapshot')
    if 'minutes' in prefs and (type(prefs['minutes']) is not int or not 1 <= prefs['minutes'] <= 1440):
        raise ValueError('Invalid default duration')
    if 'view' in prefs and prefs['view'] not in ('table', 'thumbnails'):
        raise ValueError('Invalid default Browse view')
    if 'preview_chars' in prefs and (type(prefs['preview_chars']) is not int or not 100 <= prefs['preview_chars'] <= 1000000):
        raise ValueError('Invalid document preview limit')
    sizes = {key: seed[key] for key in CONFIG_KEYS if key in seed}
    image_sizes(sizes)
    incoming = {**prefs, 'default_provider': default_row[0] if default_row else None, 'image_sizes': sizes}
    if preserve:
        incoming = {key: value for key, value in incoming.items() if key not in current}
        if current.get('default_provider') is None and default_row:
            incoming['default_provider'] = default_row[0]
    else:
        for key in allowed - set(prefs):
            db.execute('DELETE FROM setting WHERE key=?', (key,))
    save_settings(db, incoming)


def initialize_configuration(db, path, seed):
    if db.execute("SELECT 1 FROM setting WHERE key='configuration_v05'").fetchone():
        return
    with transaction(db):
        if db.execute("SELECT 1 FROM setting WHERE key='configuration_v05'").fetchone():
            return
        configured = db.execute('SELECT 1 FROM catalog_configuration').fetchone()
        if configured:
            seed_runtime(db, seed, preserve=True)
        else:
            apply_snapshot(db, path, seed)
        save_settings(db, {'configuration_v05': True})


def apply_snapshot(db, path, seed):
    # Caller owns the transaction, including validation and any replacement of policies.
    db.execute('UPDATE llm_provider SET enabled=0')
    seed_runtime(db, seed)
    db.execute('DELETE FROM folder_route')
    db.execute('DELETE FROM folder_group_route')
    configure(db, path, seed, in_transaction=True)

    def policy(values):
        local = values.get('local_only', False)
        if type(local) is not bool:
            raise ValueError('local_only must be true or false')
        name = values.get('provider')
        provider = db.execute('SELECT provider_id FROM llm_provider WHERE name=?', (name,)).fetchone()
        if name is not None and (provider is None or name not in provider_names):
            raise ValueError(f'Unknown provider in folder policy: {name}')
        return local, provider[0] if provider else None

    provider_names = provider_snapshot(seed)[0]
    for group in seed.get('folder_groups', []):
        gid = db.execute('SELECT group_id FROM folder_group WHERE name=?', (group['name'],)).fetchone()[0]
        rule = policy(group)
        if any(rule):
            db.execute('INSERT INTO folder_group_route VALUES (?,?,?)', (gid, *rule))
        for root in group['paths']:
            rule = policy(root)
            if any(rule):
                root_path = path_key(path.parent / root['path']).rstrip('/') + '/'
                db.execute('INSERT INTO folder_route VALUES (?,?,?,?)', (gid, root_path, *rule))
    save_settings(db, {'configuration_v05': True})


def export_snapshot(db):
    live = settings(db)
    profiles, names = {}, {}
    for pid, name, raw, enabled in db.execute('SELECT provider_id,name,profile_json,enabled FROM llm_provider ORDER BY name'):
        profile = dict(json.loads(raw), enabled=bool(enabled))
        if profile['backend'] == 'ollama':
            profile.setdefault('ollama_url', 'http://127.0.0.1:11434')
        profiles[name] = profile
        names[pid] = name
    tags = {}
    for name, alias in db.execute('SELECT tag_key,alias_key FROM tag_alias JOIN tag USING(tag_id) ORDER BY 1,2'):
        tags.setdefault(name, []).append(alias)
    group_rows = db.execute('''SELECT g.*,local_only,provider_id FROM folder_group g
        LEFT JOIN folder_group_route USING(group_id) ORDER BY sort_order,name''')
    groups = []
    for row in group_rows:
        roots = db.execute('''SELECT p.*,local_only,provider_id FROM folder_group_path p
            LEFT JOIN folder_route USING(group_id,root_path) WHERE group_id=? ORDER BY root_path''', (row['group_id'],))
        paths = [dict(path=r['root_path'], recursive=bool(r['recursive']), local_only=bool(r['local_only']),
                      provider=names.get(r['provider_id'])) for r in roots]
        groups.append(dict(name=row['name'], enabled=bool(row['enabled']), sort_order=row['sort_order'],
                           paths=paths, local_only=bool(row['local_only']), provider=names.get(row['provider_id'])))
    definitions = []
    rows = db.execute('''SELECT c.*,v.version_no,v.prompt_or_handler,v.output_schema_json
        FROM classifier c JOIN classifier_version v ON v.classifier_version_id=c.current_version_id ORDER BY name''')
    for row in rows:
        cid = row['classifier_id']
        mappings = db.execute('SELECT file_type,is_initial_tagger FROM file_type_classifier WHERE classifier_id=? ORDER BY file_type',
                              (cid,)).fetchall()
        required = db.execute('''SELECT tag_key FROM classifier_required_tag JOIN tag USING(tag_id)
                               WHERE classifier_id=? ORDER BY tag_key''', (cid,))
        definitions.append(dict(name=row['name'], enabled=bool(row['enabled']), method=row['method'],
                                version=row['version_no'], prompt_or_handler=row['prompt_or_handler'],
                                output_schema=json.loads(row['output_schema_json']),
                                file_types=[m[0] for m in mappings], initial_tagger=any(m[1] for m in mappings),
                                required_tags=[r[0] for r in required]))
    return {'folder_groups': groups, 'classifiers': definitions, 'tags': tags,
            'llm': {'profiles': profiles, 'default': names.get(live.get('default_provider'))},
            'settings': {key: live[key] for key in ('minutes', 'view', 'preview_chars') if key in live},
            **{key: value for key,value in live.get('image_sizes', {}).items() if key in CONFIG_KEYS}}


def fingerprint(snapshot):
    return hashlib.sha256(encode(snapshot).encode()).hexdigest()


def differences(before, after):
    def entries(snapshot):
        return {
            'folder groups': {r['name']: {k:v for k,v in r.items() if k != 'paths'} for r in snapshot['folder_groups']},
            'folder roots': {f"{g['name']} / {p['path']}":p for g in snapshot['folder_groups'] for p in g['paths']},
            'classifiers': {r['name']: r for r in snapshot['classifiers']},
            'tag aliases': {alias: name for name, aliases in snapshot['tags'].items() for alias in aliases},
            'providers': snapshot['llm']['profiles'],
            'settings': {**snapshot['settings'], 'default provider':snapshot['llm']['default'],
                         **{key: snapshot.get(key) for key in CONFIG_KEYS}},
        }
    old, new = entries(before), entries(after)
    changes = []
    for category, items in old.items():
        current = new[category]
        for key in sorted(set(items) | set(current)):
            if key not in items:
                action = 'add'
            elif key not in current:
                action = 'remove'
            elif items[key] == current[key]:
                continue
            elif isinstance(items[key], dict) and items[key].get('enabled') and not current[key].get('enabled'):
                action = 'disable'
            else:
                action = 'update'
            change = {'action': action, 'section': category, 'name': key}
            if category in ('folder groups', 'folder roots', 'settings', 'tag aliases'):
                change.update(before=items.get(key), after=current.get(key))
            changes.append(change)
    return changes


def preview_import(db, path, seed):
    with closing(sqlite3.connect(':memory:')) as copy:
        db.backup(copy)
        prepare_database(copy)
        before = export_snapshot(copy)
        with transaction(copy):
            apply_snapshot(copy, Path(path), seed)
        return {'changes': differences(before, export_snapshot(copy)), 'baseline': fingerprint(before)}


def import_snapshot(db, path, seed, baseline=None):
    with transaction(db):
        before = export_snapshot(db)
        if baseline and baseline != fingerprint(before):
            raise ValueError('Configuration changed since the preview. Preview the import again.')
        apply_snapshot(db, Path(path), seed)
        return {'changes': differences(before, export_snapshot(db))}


def export_to(db, path):
    path = Path(path)
    # Prevent accidental replacement of an existing seed or a database/log.
    with path.open('x', encoding='utf-8') as destination:
        destination.write(json.dumps(export_snapshot(db), indent=2, ensure_ascii=False) + '\n')
    return {'exported': str(path)}

