"""python3 -m server [run|link|revoke|proverka] [--config ФАЙЛ]"""
import argparse
import os
import sys

from . import config, paperclip, proverka, store, web


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m server', description='Пульт агентства')
    ap.add_argument('cmd', nargs='?', default='run', choices=('run', 'link', 'revoke', 'proverka'))
    ap.add_argument('--config', help='файл настроек (по умолчанию ~/.config/pult/config.json или PULT_CONFIG)')
    args = ap.parse_args(argv)
    try:
        cfg = config.load(args.config)
        store.ensure_dir(cfg['state_dir'])
        auth = store.Auth(cfg['state_dir'])
        if args.cmd == 'proverka':
            return proverka.run(cfg)
        if args.cmd == 'revoke':
            auth.revoke_all()
            print('Все входы отозваны.')
        elif args.cmd == 'link':
            url = 'http://localhost:%d/login#%s' % (cfg['port'], auth.new_link())
            path = cfg['link_file']
            text = '[InternetShortcut]\r\nURL=%s\r\n' % url if path.lower().endswith('.url') else url + '\n'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                try:
                    os.fchmod(f.fileno(), 0o600)
                except OSError:
                    pass  # диск Windows прав не держит
                f.write(text)
            print('Ссылка входа записана в %s (одноразовая, действует час).' % path)
        else:
            config.read_key(cfg)
            srv = web.Server(cfg)
            print('Пульт: http://localhost:%d' % srv.server_address[1], flush=True)
            srv.serve_forever()
    except (paperclip.Down, paperclip.Rejected) as e:
        print('Paperclip не отвечает: %s' % e, file=sys.stderr)
        return 1
    except config.ConfigError as e:
        print('Пульт не запущен: %s' % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
