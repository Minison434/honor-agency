# Honor Agency

Honor Agency is a team of AI agents that runs paid advertising (Meta and Telegram Ads) for clients. Each agent has a role, a set of rules and a task queue. People make the decisions that matter: calls, deals, money, sending anything to a client, and switching ads on.

This repository holds the documentation for the system (what it is, how to install it, how to connect accounts and how to keep it safe) and the code of its components: `agents/` (role instructions), `tools/` (watcher, bridge, bot and other tools) and `tower/` (3D tower and control panel). Programs that the installer puts on the machine (Paperclip, Claude Code and others) are not part of this repository.

Русская версия: [README.ru.md](README.ru.md).

## What it does

- Reads Meta ad accounts every day (read only) and writes a short warning report.
- Collects Meta statistics into files for analysis.
- Reads client chats and turns requests and deadlines into a daily summary.
- Transcribes client voice messages to text on the local machine.
- Watches Telegram Ads balances and can top up or stop ads under strict rules (off by default).
- Turns a proposed change in Meta into a file. The change runs only after it is accepted and confirmed by a person.
- Writes a row into a spreadsheet and a card on a board in Microsoft 365, only with a one-time permit.
- Gives the owner a Telegram bot that takes tasks and reports results.
- Turns new messages in client work chats and events from the daily summaries into tasks for the agents.
- Publishes posts to one Facebook Page and one Instagram account from a plan that a person has approved (off by default).
- Replies in Instagram Direct with a prepared text when a message matches a keyword rule (off by default), and lists who is still waiting for a reply.
- Makes verified backup copies of the agency files and the Paperclip database dump.

## What it does not do

- The agents do not send anything to clients or third parties. Their drafts go to the owner for approval. Two separate programs do write outside, both off by default: `tools/posting` publishes posts from an approved plan, and `tools/otvet` answers incoming Direct messages with a fixed text. Neither of them uses a language model.
- It does not create new ads, campaigns or ad groups that go live. New ad groups are created paused. The one exception is the group replacement in `tools/metaexec` (off by default, needs approval): it pauses the old group and switches on its copy.
- It does not change payments, billing, roles, pixels or delete anything in Meta.
- It does not turn on ads on its own initiative. Switching on is done by a person, apart from the approved group replacement above.
- It does not handle calls, deals or contracts.
- It does not read passwords, SMS codes or keys that are not meant for it.

## Diagram

```mermaid
flowchart LR
    Owner[Owner / Telegram bot] --> Strat[Strategist]
    Strat --> TL[Team lead]
    TL --> Agents[Role agents]
    Agents --> PC[Paperclip task board]
    Agents --> CC[Claude Code]
    Readers[Read-only tools] --> Meta[(Meta Graph API)]
    Readers --> TGA[(Telegram Ads cabinet)]
    Readers --> Inbox[(Inbox folder)]
    Inbox --> Agents
    Writer[Meta writer] -->|only accepted proposal| Meta
    TL -->|accepts in Paperclip| Writer
    Human[Person] -->|live switch, resolve| Writer
    Human -->|live switch| TGA
    MS[Microsoft 365 writer] -->|only with permit| MS365[(Excel and Planner)]
```

## Tower

A 3D building of the agency: each floor is a project, the people on it are the agents working on that project. A control panel shows who is waiting for your answer and lets you create and manage tasks in Paperclip. Details, limits and what has not been checked: [tower/README.md](tower/README.md).

## Limitations

- Launching ads through the Meta MCP server is not ready and is not part of this repository.
- Automatic replies through the API (`tools/otvet`) need Meta app review: without Advanced Access only people who have a role on the app can be answered.
- Tests use fake Meta and Paperclip servers. Posting, automatic replies, group replacement, intake from chats and the backup units have not been verified on live services or on a real machine from this copy of the repository. See the "Not checked" notes in each tool's documentation.
- The documentation of the individual tools is written in Russian.

## Roles

| Role | What it does | What it does not do |
|---|---|---|
| Team lead | Gives tasks, checks results against the criteria, accepts or returns them | Does not talk to the owner directly |
| Strategist | Main contact with the owner, client plans, decisions log | Does not give tasks or accept work |
| Buyer | Suggests changes to campaigns, checks pixel and events, Telegram Ads | Changes nothing by itself |
| Report analyst | Morning figures and reports on time | Does not change campaigns |
| Creative analyst | Reviews results of own creatives, writes briefs for new ones | Does not publish creatives |
| Recon analyst | Researches competitors and creatives from open sources | Does not copy other people's work |
| Designer | Makes layouts and videos from real client photos and videos | Does not generate people, backgrounds or music |
| Copywriter | Writes ad texts, texts for layouts, draft messages | Does not send messages |
| Lead scout | Finds suitable job leads in public sources | Sends nothing to anyone |
| Presale | Prepares replies, strategy and test tasks for leads | Sends nothing |
| Manager bot (Управляющий) | Telegram bot for the owner: takes tasks, reports results | Does not send to clients |

## What you need to run it

- Windows with WSL 2 (Ubuntu) or a Linux machine. The read-only tools run on systemd timers.
- Python 3.12 (the bot and the tools).
- Node.js 24.11 or newer (Paperclip; the Microsoft 365 writer needs 22 or newer).
- ffmpeg in PATH and the Python packages for voice transcription.
- Claude Code and your own Claude account or API key. See [docs/02-claude.md](docs/02-claude.md).
- Paperclip, running locally on port 3100. See [docs/01-ustanovka.md](docs/01-ustanovka.md).
- Chromium for Playwright (Telegram Ads and Microsoft 365 browser work).
- Your own access tokens and logins for each service. See [docs/03-dostupy.md](docs/03-dostupy.md).

## Quick start

1. Read [docs/01-ustanovka.md](docs/01-ustanovka.md): what to install and in which order.
2. Read [docs/02-claude.md](docs/02-claude.md): how agents use Claude.
3. Read [docs/03-dostupy.md](docs/03-dostupy.md): which access each service needs and how to store it.
4. Send [docs/04-dostup-klienta.md](docs/04-dostup-klienta.md) ([Ukrainian](docs/04-dostup-klienta.uk.md)) to the client.
5. Read [docs/05-roli-i-priemka.md](docs/05-roli-i-priemka.md) and [docs/06-bezopasnost.md](docs/06-bezopasnost.md) before you turn on anything that writes.
6. Keep [docs/07-problemy.md](docs/07-problemy.md) at hand.
7. Official pages behind the facts, with check dates: [docs/istochniki.md](docs/istochniki.md).

The documents under `docs/` are written in Russian.

Code and install instructions for each tool: [tools/README.md](tools/README.md) and [agents/INSTALL.md](agents/INSTALL.md).

Start in read-only mode. Turn on writes only after the owner says yes in writing.

## Status

| Part | Status | Where |
|---|---|---|
| Agent roles and common rules | Ready (install by instructions) | `agents/` |
| Daily Meta warning report (watcher) | Ready (timer after a test run) | `tools/metaguard` |
| Summary builder for client chats | Ready (runs after the watcher) | `tools/bridge` |
| Meta writer with approval | In progress (v0, writes to accounts off by default) | `tools/metaexec` |
| Telegram Ads reader and top-up rules | In progress (live off by default) | `tools/tgads` |
| Manager bot for the owner | Ready (install by instructions) | `tools/bot` |
| Voice transcription | Ready (local, runs by cron) | `tools/asr` |
| Microsoft 365 writer | In progress (live pages not yet verified) | not in this repository yet |
| Meta statistics reader | Ready (install by instructions) | `tools/metacollect` |
| Intake of client messages and events | Ready to try (live off by default) | `tools/intake` |
| Post publishing by an approved plan | In progress (live off by default, not verified live) | `tools/posting` |
| Instagram Direct auto reply | In progress (live off by default, needs Meta app review) | `tools/otvet` |
| Backup and rights audit | In progress (units not installed or verified) | `tools/backup` |
| Launching ads through Meta MCP | Not ready | not in this repository |
| Tower (agency interface) | Ready to try | `tower/` |

## License

Source-available under the PolyForm Noncommercial License 1.0.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

This code is open to read, use and change for noncommercial purposes. It is not open source. You may not sell it or use it for commercial purposes without written permission from the author.

Third-party software and its licenses: [THIRD-PARTY.md](THIRD-PARTY.md).

## Authors

Author: Minison434. Made with Claude, an AI model by Anthropic. This project is not affiliated with or endorsed by Anthropic.
