"""Настройки пульта: JSON-файл (по умолчанию ~/.config/pult/config.json или PULT_CONFIG)."""
import json
import os
import stat

LEAD_AGENT_ID = ''   # не задан: Тимлид ищется по имени роли
DEFAULTS = {
    'paperclip_url': 'http://127.0.0.1:3100/api',
    'company_id': '',
    'key_file': '~/.config/pult/key',
    'state_dir': '~/.local/state/pult',
    'link_file': '',          # куда `link` пишет ссылку входа; пусто = state_dir/login-link.txt
    'host': '127.0.0.1',
    'port': 8790,
    'lead_agent_id': LEAD_AGENT_ID,
    'owner_user_id': '',      # обязательно: id владельца в Paperclip
    'dist_dir': '',           # пусто = dist/ в репо
}


class ConfigError(Exception):
    pass


def default_path():
    return os.environ.get('PULT_CONFIG') or os.path.expanduser('~/.config/pult/config.json')


def load(path=None):
    path = path or default_path()
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except OSError:
        raise ConfigError('нет файла настроек: %s' % path)
    except ValueError:
        raise ConfigError('файл настроек не разбирается как JSON: %s' % path)
    cfg = dict(DEFAULTS, **raw)
    for k in ('key_file', 'state_dir', 'link_file', 'dist_dir'):
        if cfg[k]:
            cfg[k] = os.path.expanduser(cfg[k])
    if not cfg['company_id']:
        raise ConfigError('в настройках нет company_id')
    if not cfg['owner_user_id']:
        raise ConfigError('в настройках нет owner_user_id (id владельца в Paperclip)')
    if not cfg['link_file']:
        cfg['link_file'] = os.path.join(cfg['state_dir'], 'login-link.txt')
    if not cfg['dist_dir']:
        cfg['dist_dir'] = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'dist')
    return cfg


def read_key(cfg):
    """Ключ читается при каждом запросе (смена ключа без перезапуска). Чужие права на файл: отказ."""
    path = cfg['key_file']
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        with open(path, encoding='utf-8') as f:
            key = f.read().strip()
    except OSError:
        raise ConfigError('не читается файл ключа')
    if mode & 0o077:
        raise ConfigError('файл ключа открыт другим пользователям, нужно chmod 600')
    if not key or any(c.isspace() for c in key):
        raise ConfigError('файл ключа пуст или в нём не только ключ')
    return key
