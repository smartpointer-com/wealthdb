package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/errs"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/loader"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/wizard"
	"golang.org/x/term"
)

func init() {
	register("config", cmdConfig)
}

func cmdConfig(ctx context.Context, g globalFlags, subargs []string, stdin io.Reader, stdout, stderr io.Writer) error {
	fs := flag.NewFlagSet("wealthdb config", flag.ContinueOnError)
	fs.SetOutput(stderr)
	walk := fs.Bool("wizard", false, "walk the step-by-step setup, whatever the config holds")
	fs.Usage = func() {
		fmt.Fprintf(stderr, `usage: wealthdb [-c <file>] config [--wizard] [<section>]
       wealthdb [-c <file>] config validate

Set up wealthdb: the currency of the reports, the banks and brokers to
read, the dashboards and the MCP server. Every answer is saved in
wealthdb.cfg at once. q or Ctrl+C stops, and the next run starts from
what is saved. A run ends with the sources that have no data yet, and
the one command that collects them: wealthdb refresh.

A first run walks the setup step by step, and a run again goes on with
it until every step holds an answer: a currency, a source, and the
dashboards and the MCP server on or off. Then the command is a menu of
every section, each with its saved value. --wizard walks the steps
again. A section's name opens that section alone:
%s

The AI model, the reports' options and the ledger files are set in the
menu too. The other settings are edited in the file; the menu lists
them with their docs. validate checks the file as every command reads
it, and exits 0 when it is valid: run it after an edit by hand. It
needs no terminal.

-c names another config file, to try a setup or keep several. Such a
config is a setup of its own: its data folder is the folder of the
config file. The data folder of the default config is
WEALTHDB_DATA_ROOT, else $XDG_DATA_HOME/wealthdb, else
~/.local/share/wealthdb. The setup needs an interactive terminal.
`, sectionList())
	}
	if err := parseFlags(fs, subargs, "config"); err != nil {
		return err
	}
	if fs.NArg() > 1 {
		fs.Usage()
		return errs.Newf(errs.ExitUsage, "config: name one section at most")
	}
	if fs.Arg(0) == "validate" {
		if *walk {
			return errs.Newf(errs.ExitUsage, "config: validate takes no --wizard")
		}
		return validateConfig(g.ConfigPath, stdout)
	}
	// A name that is no section is a bad argument, whatever the input is.
	if name := fs.Arg(0); name != "" && !wizard.HasSection(name) {
		fs.Usage()
		return errs.Newf(errs.ExitUsage, "config: no section %q (want one of %s, or validate)",
			name, strings.Join(wizard.Sections(), ", "))
	}

	// A test drives the setup with a reader that is no *os.File; a real
	// file that is not a terminal is a pipe or a redirect, refused so a
	// script cannot answer for a person.
	var tty wizard.Terminal
	if f, ok := stdin.(*os.File); ok {
		fd := int(f.Fd())
		if !term.IsTerminal(fd) {
			return errs.Newf(errs.ExitUsage,
				"'%s' needs an interactive terminal; run it in one, or edit the file (docs/DESIGN.md §5)",
				setupCommand(g.ConfigPath))
		}
		if os.Getenv("TERM") != "dumb" {
			tty = rawTerminal{fd: fd}
		}
		stop := stopOnSignal(fd, stdout, colors(stdout), setupCommand(g.ConfigPath))
		defer stop()
	}

	if err := os.MkdirAll(filepath.Dir(g.ConfigPath), 0o755); err != nil {
		return errs.Wrap(errs.ExitOpenFailed, fmt.Errorf("create config dir: %w", err))
	}
	root, fromEnv := config.DataRoot(g.ConfigPath)
	kind, _ := engineKind()
	return wizard.Run(wizard.Options{
		ConfigPath:      g.ConfigPath,
		DataRoot:        root,
		DataRootFromEnv: fromEnv,
		OwnSetup:        !config.IsDefault(g.ConfigPath),
		Locale:          hostLocale(),
		In:              stdin,
		Out:             stdout,
		Terminal:        tty,
		Wizard:          *walk,
		Section:         fs.Arg(0),
		Program:         commandFor(g.ConfigPath, ""),
		InContainer:     kind == engineContainer,
		Colors:          colors(stdout),
		Actions: wizard.Actions{
			Init: func() error {
				cfg, err := g.loadConfig()
				if err != nil {
					return err
				}
				return createGold(ctx, g, cfg, stdout)
			},
			Load:   func(id string) error { return cmdLoad(ctx, g, []string{id}, nil, stdout, stdout) },
			Reset:  func(id string) error { return cmdReset(ctx, g, []string{id}, nil, stdout, stdout) },
			Loaded: loadedSources,
			Unconvertible: func(path, currency string) ([]string, error) {
				return unconvertibleCurrencies(ctx, path, currency)
			},
			TestModel: func(m config.ModelConfig) (string, error) { return testModel(ctx, m) },
			Run:       hostRun(kind, g.ConfigPath, stdin, stdout, stderr),
		},
	})
}

// hostRun is the setup's Run action (wizard.Actions.Run): a wealthdb
// command run on the computer with the terminal, for the config at path,
// as commandFor writes it. It is the program this run was started by
// (WEALTHDB_ENTRY, the launcher's), else the one on the PATH. Only the
// native engine runs on the computer. The container engine is inside its
// container, so it has no such action, and the setup names the command
// instead. While the command runs, an interrupt is its own (running):
// the command stops as it does, and says how to go on.
func hostRun(kind, path string, stdin io.Reader, stdout, stderr io.Writer) func([]string) error {
	if kind != engineNative {
		return nil
	}
	return func(args []string) error {
		if ownConfig(path) {
			args = append([]string{"-c", path}, args...)
		}
		bin := os.Getenv("WEALTHDB_ENTRY")
		if bin == "" {
			var err error
			if bin, err = exec.LookPath("wealthdb"); err != nil {
				return fmt.Errorf("wealthdb is not on the PATH")
			}
		}
		c := exec.Command(bin, args...)
		c.Stdin, c.Stdout, c.Stderr = stdin, stdout, stderr
		// The setup has listed what refresh collects.
		c.Env = append(os.Environ(), "WEALTHDB_REFRESH_LISTED=1")
		running.Store(true)
		defer running.Store(false)
		err := c.Run()
		var failed *exec.ExitError
		if errors.As(err, &failed) {
			return &wizard.CommandFailed{Err: err}
		}
		return err
	}
}

// running is set while hostRun runs a command. The terminal sends an
// interrupt to the command too, so the setup leaves it to the command
// (stops).
var running atomic.Bool

// stops says the signal s stops the setup: a hangup or a termination
// always, an interrupt unless a command of the setup runs (running).
func stops(s os.Signal) bool {
	return s != os.Interrupt || !running.Load()
}

// validateConfig is `wealthdb config validate`: the verdict on the
// config at path. A config with no setup, or one not finished, is a
// usage error that names the setup; a config the engine refuses exits 1.
func validateConfig(path string, stdout io.Writer) error {
	st, ok, err := wizard.Check(path)
	switch {
	case err == nil:
		fmt.Fprintln(stdout, ok)
		return nil
	case st == config.StateAbsent || st == config.StateUnfinished:
		return errs.Newf(errs.ExitUsage, "%s. Run: %s", err.Error(), setupCommand(path))
	}
	return fmt.Errorf("the config is not valid: %w", err)
}

// testModel asks the model a one-word question, with a ceiling that lets
// a local server load the model first.
func testModel(ctx context.Context, m config.ModelConfig) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Minute)
	defer cancel()
	reply, err := callLLM(ctx, &m, "Answer with the single word OK.", "Are you there?")
	// callLLM names an error status "HTTP <code> from <url>", and a body
	// it cannot read "decode response": the server answered both.
	if err != nil && (strings.HasPrefix(err.Error(), "HTTP ") || strings.HasPrefix(err.Error(), "decode response")) {
		return "", &wizard.ModelRefused{Err: err}
	}
	return reply, err
}

// sectionList is the names of the sections for the usage text, two
// spaces in, in lines of at most 72 columns.
func sectionList() string {
	var lines []string
	line := ""
	for _, name := range wizard.Sections() {
		if line != "" && len(line)+len(name)+2 > 70 {
			lines, line = append(lines, line+","), ""
		}
		if line != "" {
			line += ", "
		}
		line += name
	}
	return "  " + strings.Join(append(lines, line), "\n  ")
}

// colors is the palette for what a command prints to w: colors when w
// is a terminal that takes them. NO_COLOR set to anything but the empty
// string, or a TERM of dumb, turns them off (https://no-color.org).
func colors(w io.Writer) wizard.Palette {
	f, ok := w.(*os.File)
	return wizard.Colors(ok && term.IsTerminal(int(f.Fd())) &&
		os.Getenv("NO_COLOR") == "" && os.Getenv("TERM") != "dumb")
}

// rawTerminal is the terminal on fd.
type rawTerminal struct{ fd int }

// Raw puts the terminal in raw mode; restore puts it back.
func (t rawTerminal) Raw() (func(), error) {
	st, err := term.MakeRaw(t.fd)
	if err != nil {
		return nil, err
	}
	return func() { _ = term.Restore(t.fd, st) }, nil
}

// Rows is the height of the terminal's window, 0 when it cannot be read.
func (t rawTerminal) Rows() int {
	_, rows, err := term.GetSize(t.fd)
	if err != nil {
		return 0
	}
	return rows
}

// stopOnSignal makes an interrupt, a hangup or a termination stop the
// setup at once (stops): a write under way finishes, the terminal is put
// back as it was, and the process exits 130. Every answer confirmed
// before is on disk. The returned function puts the terminal back and
// ends the watch, for every other way out, a panic included.
func stopOnSignal(fd int, out io.Writer, p wizard.Palette, command string) func() {
	orig, err := term.GetState(fd)
	restore := func() {
		if err == nil {
			_ = term.Restore(fd, orig)
		}
	}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	go func() {
		for s := range sig {
			if !stops(s) {
				continue
			}
			wizard.WaitForSave()
			restore()
			fmt.Fprint(out, "\n"+wizard.Stopped(p, command))
			os.Exit(130)
		}
	}()
	return func() {
		signal.Stop(sig)
		close(sig)
		restore()
	}
}

// hostLocale is the locale the wrapper forwards from the host, else the
// engine's own environment.
func hostLocale() string {
	for _, k := range []string{"WEALTHDB_LOCALE", "LC_ALL", "LC_MONETARY", "LANG"} {
		if v := os.Getenv(k); v != "" {
			return v
		}
	}
	return ""
}

// unconvertibleCurrencies are the currencies of money the database at
// path holds amounts in that no exchange rate connects to currency
// (unconvertibleMoney).
func unconvertibleCurrencies(ctx context.Context, path, currency string) ([]string, error) {
	db, err := gold.Open(path, gold.ModeReadOnly)
	if err != nil {
		return nil, err
	}
	defer db.Close()
	return unconvertibleMoney(ctx, db, currency)
}

// loadedSources are the sources the database at path holds.
func loadedSources(path string) ([]string, error) {
	db, err := gold.Open(path, gold.ModeReadOnly)
	if err != nil {
		return nil, err
	}
	defer db.Close()
	return loader.New(db).ListSourceIDs(context.Background())
}
