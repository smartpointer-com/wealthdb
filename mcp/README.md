# mcp — the reports for AI agents (optional)

This server lets an AI agent answer questions about the household's
money. A model asks "what did we spend on groceries last year" and gets
the same table `wealthdb spending` prints. The server is optional.

It works with any agent that speaks [MCP](https://modelcontextprotocol.io/),
the common way for AI agents to use tools: Claude Desktop and Claude
Code, Cursor, LM Studio, open-webui, or a custom agent.

An agent can ask:

- what is held, where, and what it is worth, on any date;
- how the investments did, and against a benchmark;
- what was gained or lost;
- what is really owned once every fund is looked through to what it
  holds;
- what the holdings yield, and how they move with interest rates;
- what was spent, what came in, and where the cash went;
- whether the data is current.

[What a model can ask](#what-a-model-can-ask) lists every tool.

The server can only read. It can never change anything:

- it has no tool that writes;
- it opens the database read-only, for one call at a time;
- it holds no credential, and it makes no connection out of the
  computer.

As a container, it is walled in further. The data and the config are
mounted read-only. Its own file system is read-only too. It holds none
of the special system rights (capabilities) that a Linux process can
hold.

A second address of the server hides amounts and account numbers, for
a model that runs elsewhere
([Two endpoints](#two-endpoints-full-and-redacted)).

Every call reads the live database, so an answer is as fresh as the
last `wealthdb load`. There is nothing to refresh. A load that starts
during a call waits a few seconds for the call to finish. A call that
starts during a load also waits a few seconds for it to finish.

Where the engine is a program on the computer and not a container, the
server is one too. It takes the same commands and needs no Docker.
Under launchd on a Mac, or systemd on Linux, it starts again at login.
It still has no tool that writes, and it still opens the database
read-only. The read-only mounts and file system are the container's
alone.
[NATIVE.md](../wealthdb/docs/NATIVE.md) has the details, and how to
run the server on a computer where no one is signed in.

The server is part of the **wealthdb** suite: see [the architecture
overview](../DESIGN.md). The main command runs it, and
`wealthdb mcp help` says what each of its commands does:

```sh
wealthdb mcp start | stop | status | restart | logs | stdio | url | serve
```

## Enable it

Turn the MCP server on in the setup:

```sh
wealthdb config mcp-server
```

This writes the `mcp` block of `wealthdb.cfg`:
`"mcp": { "enabled": true, "port": 3300 }`. `port` is the port the
server answers on, 3300 by default.

The server needs no image of its own. It is the engine itself, run as
`wealthdb mcp-serve` in the engine image (`wealthdb:latest`, or the
checkout's tag). So build the engine as usual (`wealthdb build`).

## Start it and connect a client

```sh
wealthdb mcp start     # runs the server; generates a token on first start
wealthdb mcp url       # prints the URL and the header to paste
```

The token is a password that every request over HTTP must carry.

At a terminal, once something loaded, `wealthdb refresh` starts the
server when it is on and has never run (`wealthdb mcp start --if-new`).
It does so only with token authentication, the default. A server that
was stopped stays stopped, and refresh prints the command that starts
it.

There are two ways to connect an agent. An agent that connects over
HTTP takes the URL and the header:

```json
{
  "mcpServers": {
    "wealthdb": {
      "type": "http",
      "url": "http://127.0.0.1:3300/mcp",
      "headers": { "Authorization": "Bearer <token from wealthdb mcp url>" }
    }
  }
}
```

An agent that starts the server itself runs `wealthdb mcp stdio`
instead. It needs no token, because it runs under the same account on
the computer:

```json
{
  "mcpServers": {
    "wealthdb": { "command": "wealthdb", "args": ["mcp", "stdio"] }
  }
}
```

Give the full path to `wealthdb` if the agent does not see the shell's
`PATH`.

To try it without real data, `make demo` builds an invented household
([demo/README.md](../demo/README.md)). `make demo-mcp` then serves it
on port 3400, in the container `wealthdb-mcp-demo` for the default demo
folder.

## Claude Desktop

Claude Desktop runs the server itself, over stdio. Its *Add custom
connector* dialog does not work for wealthdb. Claude reaches a custom
connector
[from Anthropic's servers](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp),
and those cannot reach a server that answers on this computer only,
or one behind an SSH tunnel.

Open **Settings → Developer → Edit Config**. It edits
`claude_desktop_config.json`. Add the server, then quit and reopen the
app:

```json
{
  "mcpServers": {
    "wealthdb": {
      "command": "/path/to/wealthdb",
      "args": ["mcp", "stdio"],
      "env": {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "WEALTHDB_DATA_ROOT": "/path/to/data-root"
      }
    }
  }
}
```

A desktop app does not get the shell's environment, so the config
passes it:

- `command` is the full path to the `wealthdb` command.
- Where the server is a container, `PATH` must hold the folder that
  `docker` is in.
- `WEALTHDB_DATA_ROOT` is needed only when the default config's data
  folder (its data root) is not the default folder. The same holds for
  `XDG_CONFIG_HOME` and the config file.
- `WEALTHDB_CONFIG` names a config elsewhere. Its folder is then the
  data root, and `WEALTHDB_DATA_ROOT` is not read.

When wealthdb runs on another computer, the command is `ssh`. It needs
no tunnel, no port and no token:

```json
{
  "mcpServers": {
    "wealthdb": {
      "command": "/usr/bin/ssh",
      "args": ["-T", "-o", "BatchMode=yes", "<host>",
               "env", "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
               "WEALTHDB_DATA_ROOT=/path/to/data-root",
               "/path/to/wealthdb", "mcp", "stdio"]
    }
  }
}
```

SSH must sign in without a prompt, with a key that ssh-agent holds.
Run `ssh <host> true` once in a terminal to accept the host key.

Claude Desktop sends each result to Anthropic's model, which runs on
Anthropic's servers. To send redacted results instead, put
`"--privacy"` after `"stdio"`. It hides what the privacy endpoint hides:
amounts, quantities, account numbers and the names taken off statements
([Two endpoints](#two-endpoints-full-and-redacted)).

## What a model can ask

There are fourteen tools, and every parameter is optional:

| Tool | Answers |
| --- | --- |
| `holdings` | what is held, where, and what it is worth, on a date |
| `returns` | how investments performed, as time- and money-weighted returns, and against a benchmark; why net worth moved (`view: bridge`); each private holding's calls, commitment, distributions, mark and multiples, as of a day (`view: private`) |
| `gains` | what was gained or lost, realized and unrealized |
| `exposure` | what is really owned once every fund is looked through, by class, sector, country, currency, credit, maturity and issuer; and where each holding legally sits |
| `yield` | what the holdings earn, and how they move with interest rates, on a date |
| `transactions` | the individual booked lines over a window |
| `spending` | what was spent, on what, and what each portfolio paid in fees (`view: fees`) |
| `income` | what was received, from whom, and what the holdings are expected to pay |
| `cashflow` | where the cash came from and went |
| `status`, `snapshots` | whether the data is current, how far a month's return can be trusted (`marks`), and which dates it covers |
| `resolutions`, `categorizations` | the stored ticker and category answers |
| `describe` | help on any tool, column or term |

A time-weighted return measures the investments alone: money put in or
taken out does not change it. A money-weighted return measures the
money itself, so the timing of each deposit and withdrawal counts.

Each tool can also filter, sort and page its rows. A model has no tool
such as `jq` to work on a result, so the server does it. A filter is a
list of conditions on the columns a view prints. A row is kept when all
of them hold. This call asks for the bonds that mature by the end of
2030:

```json
{"view": "positions", "filter": ["asset_class = fixed_income", "maturity_date <= 2030"]}
```

The result's header restates each condition as the server read it
(`maturity_date <= 2030 (to 2030-12-31)`). A line after the rows gives
the total of the matching rows' money columns.
`describe(topic=filter)` lists the operators.

The tools are written for small local models as well as large ones:
one call usually answers a question. The server's instructions and
`describe` explain the rest to the model.

## Two endpoints: full and redacted

The server has two addresses. `/mcp` serves the full data.
`/mcp/privacy` serves the same tools in privacy mode, as the command
line's `-p` does:

- Amounts, quantities and account numbers are hidden.
- So are the names taken off statements: merchants, payers and the
  text of each statement line.
- Some account names are typed by a person: a nickname, and the name
  of a crypto, manual or declared account. Each prints as a pseudonym
  such as `manual-1`, or as a redacted account number
  ([DESIGN.md §4.6](../wealthdb/docs/DESIGN.md)). Each call numbers its
  pseudonyms from the start.
- Holdings and their names stay readable, a manual holding's name too.
  A manual holding's key is hidden like an account number.
- Other account names, spending and income categories, dates and shares
  stay readable.

A model that runs elsewhere, such as one on a provider's servers, gets
the privacy URL. No tool parameter can turn the privacy mode off.
`wealthdb mcp stdio --privacy` is the same for an agent that starts the
server itself.

## Security

- It answers on this computer only: `127.0.0.1`, and as a container
  `[::1]` too. `WEALTHDB_MCP_BIND=v6` moves a native server to `[::1]`.
  From another computer, forward the port over SSH:
  `ssh -L 3300:127.0.0.1:3300 <this-host>`.
- Every HTTP request needs the bearer token. The first start generates
  it into `$XDG_DATA_HOME/wealthdb/mcp/token` (chmod 600), or takes it
  from `WEALTHDB_MCP_TOKEN` (for example in
  `~/.secrets/wealthdb-mcp.env`).
- Turning the token off takes two settings, `"auth": "none"` and
  `"insecure": true`. `"auth": "none"` alone is refused, and every start
  and status prints a warning while the token is off.
- A request is refused when its Host header names anything but this
  computer, or when it comes from a web page of another site. A client
  in another container that reaches the server by name needs that name
  in `WEALTHDB_MCP_ALLOW_HOSTS`.
- The server's log records which tool ran and how long it took. At
  debug level it also records the call's arguments.

## Knobs

These settings are environment variables, not config:
`WEALTHDB_CONFIG`, `WEALTHDB_IMAGE_TAG`, `WEALTHDB_MCP_CONTAINER`,
`WEALTHDB_MCP_DATA_DIR`, `WEALTHDB_MCP_BIND` (`both`, `v4` or `v6`),
`WEALTHDB_MCP_TOKEN`, `WEALTHDB_MCP_AUTH` and `WEALTHDB_MCP_INSECURE`,
`WEALTHDB_MCP_CHARS` (characters per result, default 16000),
`WEALTHDB_MCP_ALLOW_HOSTS`, `WEALTHDB_MCP_ENV_FILE`. `wealthdb mcp help`
describes each.

A config that is not the default file is a setup of its own
([DESIGN.md §4.2](../wealthdb/docs/DESIGN.md#a-setup-of-its-own)):

- Its server is named `wealthdb-mcp-<name>`. `<name>` comes from the
  config's folder.
- Its token and its other files are in `mcp/` in that folder.
- Its env file is `wealthdb-mcp-<name>.env` in the secrets folder.
- `WEALTHDB_MCP_CONTAINER`, `WEALTHDB_MCP_DATA_DIR` and
  `WEALTHDB_MCP_ENV_FILE` still win over each of these.

A start never takes over a server of that name that belongs to another
setup. It refuses, says so, and removes nothing.

A call can set how many characters its result may hold, with
`max_chars`. A result that does not fit ends with a line. The line
gives the rows and characters of the whole result, the `offset` of the
next page, and the `max_chars` that returns every row at once.

After an upgrade or a rebuild, a running server keeps the old program
until it restarts. `wealthdb mcp status` says so:

- A native server under launchd, systemd or a system service restarts
  on the new engine within a few minutes.
- `wealthdb refresh` restarts an outdated container, or a server that
  `wealthdb mcp start` runs in the background, at its end. It names a
  server that runs in a terminal, and leaves it as it is.
- `wealthdb mcp restart` does it at once.

## Layout

The server keeps its files here:

```
$XDG_DATA_HOME/wealthdb/mcp/
├── token         the bearer token (chmod 600)
├── mcp.pid       the server's process (native server)
├── mcp.how       what runs it: its agent, start, a service or a terminal (native server)
├── serving       the engine program it runs (native server)
└── mcp.log       its log, where launchd does not keep it (native server)
```

[DESIGN.md](DESIGN.md#layout) lists the source files.
