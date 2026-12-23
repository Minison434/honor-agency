# Honor Agency. The Tower

A 3D building for an agency: each floor is a project, the people on a floor are the agents working on it.
It comes with a control panel: see who is waiting for your "yes", answer questions and create tasks in Paperclip.
For the owner of a small team of AI agents who would rather look at a building than at a task list.

Русская версия: [README.ru.md](README.ru.md). The interface itself is in Russian only.

![The tower with demo data](img/demo-tower.jpg)
![A project floor with demo data](img/demo-floor.jpg)

All projects, amounts and results in the demo and the screenshots are made up.

## What is inside

- `dist/honor-tower-3d.html` (created by the build): the 3D page. Opens with a double click, no server or network needed.
- `dist/lite.html`: a light version without WebGL for old tablets.
- `server/`: the control panel (Python, standard library only).
- `tools/snapshot.py`: takes a data snapshot from Paperclip for the page.

## Look at the demo

1. Build it (next section).
2. Open `dist/honor-tower-3d.html` in a browser. Without a `data.js` file next to it, the page shows the demo from `demo/demo.json`.

The wheel and arrow keys move between floors, a click opens a floor, Esc goes back to the tower.
URL options: `?fps` diagnostics, `?q=0..3` quality level, `?static` no demo activity, `?lite=0` do not offer the light version.

## Build

You need Node.js 22 or newer and [esbuild](https://esbuild.github.io/) (checked with 0.28.2).

```
npm install -g esbuild
node build.mjs                      # or: node build.mjs /path/to/esbuild, or set ESBUILD
```

The output goes to `dist/`.

## Tests

```
node --test tests/*.test.mjs                                  # model, layout, people, live data
python3 -m unittest tests.test_pult tests.test_snapshot       # panel server and snapshot, against a fake Paperclip
node tests/shots.mjs /tmp/shots                               # browser: live data
node tests/pult.mjs /tmp/pult                                 # browser: control panel
node tests/still.mjs                                          # browser: sharp still frame, slow (22 minute limit)
```

Browser tests need `dist/` and a headless Chromium: set `CHROME` to its path, otherwise `chrome-headless-shell` from PATH is used.

## Live data

The page reads `data.js` next to it and reloads it every 30 seconds. If the data is older than 10 minutes, the header shows a warning.
Without the control panel this is view only.

```
python3 tools/snapshot.py --env /path/to/.env --out dist          # --public: no names or task texts
```

The `.env` file has three lines: `PAPERCLIP_API_URL`, `PAPERCLIP_API_KEY`, `PAPERCLIP_COMPANY_ID`. Do not add it to git.
Without `--public`, `dist/data.js` contains real project names and task texts: do not publish that folder.

## Control panel

From the tower you can answer agents' questions, create tasks, comment on them, send them back, cancel them and change priority.
Data refreshes every 5 seconds. Installation, login and removal: [server/INSTALL.md](server/INSTALL.md) (in Russian).

The risks, plainly:

- The panel needs your Paperclip key with broad rights: it does all of the above in your name.
- The server listens on `127.0.0.1` only. Do not expose it to a network.
- You log in with a one-time link (valid for an hour), then the browser remembers you for 90 days. Revoke everything with `python3 -m server revoke`.
- Run the panel as a separate user so that agents cannot read the key or the link.

If your team lead agent has a fixed id, set `lead_agent_id` in the config. Otherwise the server finds it by role name.

## Not checked

- Speed on real graphics cards and tablets: browser tests use software rendering.
- Installation by `server/INSTALL.md` has not been repeated from scratch with this copy of the repository.
- Panel and snapshot tests run against a fake Paperclip. On your Paperclip version, run `python3 -m server proverka` first.
  Task acceptance and agents waking up after your answer have to be checked by hand.
- The slow `tests/still.mjs` check has not been run on this copy.

## Undo

- Viewing installs nothing: delete the folder.
- Panel: `python3 -m server revoke`, then `systemctl --user disable --now pult` (details in `server/INSTALL.md`).
- The panel changes data in Paperclip according to your actions. Removing the panel does not revert those changes.

## License

The code is under the repository license: [../LICENSE](../LICENSE). Third-party library, fonts and models: [THIRD-PARTY.md](THIRD-PARTY.md).
