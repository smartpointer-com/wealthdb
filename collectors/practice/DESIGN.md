# practice — design notes

How the practice bank is built. [README.md](README.md) says what it
does and how to run it.

## Tools

| Script | Purpose |
| --- | --- |
| [`bank.py`](bank.py) | The practice bank: its two accounts and every figure, computed from a fixed seed and the day. It reads no clock and no file. |
| [`login.py`](login.py) | Check the password, show the code and ask for it, save the session. `--check` reads the session and asks for nothing. |
| [`download.py`](download.py) | Write the bank's statements for the requested window into bronze. |
| [`load.py`](load.py) | Parse bronze into the silver tables. Rows upsert by their key. Already-loaded runs are skipped. |
| [`prune.py`](prune.py) | Reclaim bronze disk: delete non-complete run dirs. A complete dump's `load` inputs are never touched. |

The scripts need the Python standard library and the shared
`collectorkit`, and no other package.

[`tests/connect_path.py`](tests/connect_path.py) walks the whole path
at a pseudo-terminal, from `wealthdb config` and `wealthdb refresh` to a
holdings report.
`make test-wealthdb` runs it on the built engine.
