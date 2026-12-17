// Package wizard is `wealthdb config`: the setup of wealthdb.cfg, as a
// step-by-step wizard for a first setup and as a menu over its sections
// once the basics are set. Every confirmed answer is saved at once, as
// an edit of the file's own text (package jsonedit), so a run stopped
// part-way leaves what was answered, and a run again starts from it.
//
// The input is read a line at a time, so tests and a terminal that
// cannot do more drive it with typed answers. Given a Terminal, the
// menu reads single keys in raw mode instead.
package wizard

import (
	"bufio"
	"cmp"
	"errors"
	"fmt"
	"io"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/silver"
)

// Options is what a run of the setup works with.
type Options struct {
	// ConfigPath is the config file the setup edits.
	ConfigPath string
	// DataRoot is the data folder of the config's setup: the database
	// and every collector's data (config.DataRoot). DataRootFromEnv
	// says WEALTHDB_DATA_ROOT names it. OwnSetup says the config is not
	// the default one, so the data folder is the config's folder. In
	// both cases ${WEALTHDB_DATA_ROOT} stands for the folder in the
	// config, and the paths the setup writes go through the variable.
	DataRoot        string
	DataRootFromEnv bool
	OwnSetup        bool
	// Locale is the host's locale, whose region guesses the currency.
	Locale string
	In     io.Reader
	Out    io.Writer
	// Terminal, when set, puts the input in raw mode for the menu.
	Terminal Terminal
	Actions  Actions
	// Wizard walks the wizard whatever the config holds.
	Wizard bool
	// Section, when set, opens that section alone.
	Section string
	// Program is how every engine command the setup names starts: the
	// program, with the flag that names a config other than the default
	// one (`wealthdb -c <file>`). Empty: `wealthdb`.
	Program string
	// InContainer says the engine runs in a container, where localhost
	// is the container itself and not this computer.
	InContainer bool
	// Colors colors the output: for a terminal that takes colors.
	Colors Palette
}

// Terminal switches the input to raw mode and back. Rows is the height
// of its window in lines, 0 when unknown: a menu taller than the window
// shows the part around the marked line.
type Terminal interface {
	Raw() (restore func(), err error)
	Rows() int
}

// Actions are what the setup runs: each prints as its command does. A
// nil Init, Load, Reset, TestModel or Run is not offered.
type Actions struct {
	// Init creates the database, as `wealthdb init` does.
	Init func() error
	// Load loads one source, as `wealthdb load <id>` does.
	Load func(id string) error
	// Reset removes one source's data, as `wealthdb reset <id>` does.
	Reset func(id string) error
	// Loaded are the sources the database at gold holds.
	Loaded func(gold string) ([]string, error)
	// Unconvertible are the currencies of money the database at gold
	// holds amounts in that no exchange rate connects to currency: the
	// reports in currency leave those amounts out. Nil: the setup reads
	// the need for exchange rates off the config alone.
	Unconvertible func(gold, currency string) ([]string, error)
	// TestModel sends the model a short question and returns its reply.
	// A failure the server answered is a *ModelRefused.
	TestModel func(m config.ModelConfig) (string, error)
	// Run runs a command on the computer, with the terminal: args are
	// the words after `wealthdb`. A command that ran and failed is a
	// *CommandFailed. Nil where the setup cannot run one (the container
	// engine, from inside which the computer is out of reach): it names
	// the command instead.
	Run func(args []string) error
}

// command is the engine command args as this setup's program runs it:
// `wealthdb <args>`, with the config flag of Program.
func (o Options) command(args string) string {
	return cmp.Or(o.Program, "wealthdb") + " " + args
}

// CommandFailed is a command that Actions.Run ran and that failed: it
// said why itself.
type CommandFailed struct{ Err error }

func (e *CommandFailed) Error() string { return e.Err.Error() }
func (e *CommandFailed) Unwrap() error { return e.Err }

// setup is one run.
type setup struct {
	opts  Options
	store *store
	in    *bufio.Reader
	p     *prompter
	out   *screen
	// walking: the run is in the wizard, whose Banks and brokers step
	// wants a source before it goes on.
	walking bool
	// then are the commands a change of this run calls for, such as the
	// first run of the AI model. They join the to-do block the run ends
	// with.
	then []step
	// turnedOn are the servers this run turned on. They start at its end
	// (closing).
	turnedOn []server
	// practiceOffered: this run has offered to remove the practice bank
	// (offerDropPractice), and does not offer it again.
	practiceOffered bool
}

// Sections are the command-line names of the sections, in menu order.
func Sections() []string {
	var out []string
	for _, s := range sections() {
		out = append(out, s.slug())
	}
	return out
}

// HasSection says name is a section a command line can name (Sections,
// a title's first word, or a short name).
func HasSection(name string) bool {
	_, ok := sectionNamed(name)
	return ok
}

// Run is one run of `wealthdb config`: the section named, the wizard,
// or the menu. A config the engine refuses is reported and left alone.
// A q or the end of the input stops the run, and every answer confirmed
// before it is on disk.
func Run(o Options) error {
	abs, target, data, err := configFile(o.ConfigPath)
	if err != nil {
		return err
	}
	st, _, err := config.InspectBytes(data, abs)
	if st == config.StateRefused {
		return fmt.Errorf("%w%s\nFix the file, then run %s again", err, position(data, err), o.command("config"))
	}
	w := &setup{opts: o}
	s, err := openStore(abs, target, data, w.dataPath("wealthdb.db"))
	if err != nil {
		return err
	}
	in := bufio.NewReader(o.In)
	out := newScreen(o.Out, o.Colors)
	w.store, w.in, w.p, w.out = s, in, &prompter{in: in, out: out}, out

	switch {
	case o.Section != "":
		sec, ok := sectionNamed(o.Section)
		if !ok {
			return fmt.Errorf("no section %q (want one of %s)", o.Section, strings.Join(Sections(), ", "))
		}
		w.out.title(sec.title)
		err = sec.edit(w)
	case o.Wizard || st != config.StateValid || !w.answered():
		if !o.Wizard && st != config.StateAbsent {
			w.out.help("Going on with the setup. Each step shows the saved answer; Enter keeps it.")
		}
		err = w.wizard()
	default:
		err = w.menu()
	}
	quit := errors.Is(err, errQuit)
	if err != nil && !quit {
		return err
	}
	if quit {
		// A stop with a step unanswered names the setup command alone,
		// unless a change of this run calls for a command too: the to-do
		// block then lists both.
		if !w.answered() && len(w.then)+len(w.turnedOn) == 0 {
			fmt.Fprint(w.out, Stopped(o.Colors, o.command("config")))
			return nil
		}
		w.out.gap()
		fmt.Fprintln(w.out, "Stopped. Every answer so far is saved.")
	}
	return w.closing(quit)
}

// Stopped is what a setup that stops part-way prints: that the answers
// are saved, and command, which goes on with it, on a line of its own.
func Stopped(p Palette, command string) string {
	return fmt.Sprintf("\nStopped. Every answer so far is saved.\n\n"+
		"To go on with the setup, run this command:\n\n    %s\n\n", p.Cmd(command))
}

// step is one command of a to-do block, with what it does. does may
// hold several lines.
type step struct {
	command, does string
}

// todoWidth is the most characters a line of a step's does takes: the
// block's rule less the indent of the line.
const todoWidth = 72 - 6

// toDoBlock is the block a setup command ends with: the commands to run
// next, numbered, each on a line of its own with space around it,
// between two rules. It stands apart from the text before it, so it
// reads as an instruction. No step gives no block. p colors the title,
// the commands and what each does.
func toDoBlock(p Palette, steps []step) string {
	if len(steps) == 0 {
		return ""
	}
	rule := p.Help(strings.Repeat("-", 72))
	var b strings.Builder
	fmt.Fprintf(&b, "\n%s\n%s\n\n", rule, p.Title("What to do now"))
	if len(steps) == 1 {
		b.WriteString("Run this command in the terminal:\n")
	} else {
		b.WriteString("Run these commands in the terminal, in this order:\n")
	}
	for i, s := range steps {
		fmt.Fprintf(&b, "\n  %d.  %s\n\n", i+1, p.Cmd(s.command))
		for _, line := range strings.Split(s.does, "\n") {
			fmt.Fprintf(&b, "      %s\n", p.Help(line))
		}
	}
	fmt.Fprintf(&b, "%s\n", rule)
	return b.String()
}

// closing ends the run with what is left to do. `wealthdb refresh`
// works out by itself what a setup still needs, so the sources without
// data are one step, whatever their number: the list of them, and one
// question, or the one command (collectWaiting). Next come the servers
// this run turned on, then the commands left (todo). quit says the run
// was stopped: it is asked nothing more.
func (w *setup) closing(quit bool) error {
	ask := !quit && w.opts.Actions.Run != nil
	if w.answered() {
		es, err := w.entries()
		if err != nil {
			return err
		}
		if waiting := config.Waiting(feedsOf(es)); len(waiting) > 0 {
			if err := w.collectWaiting(waiting, ask); err != nil {
				return err
			}
		} else if ask && w.goldExists() {
			if err := w.startServers(); err != nil {
				return err
			}
		}
	}
	fmt.Fprint(w.out, toDoBlock(w.opts.Colors, w.todo()))
	return nil
}

// collectWaiting lists the sources that have no data yet and, with ask,
// offers to collect them now: yes runs `wealthdb refresh` for them, which
// ends with what is left after it. No, or no ask, names that command. The
// servers this run turned on are in the list: refresh starts them once
// there is data. It starts one that never ran by itself, so the command
// names only a server that was off before and may have run.
func (w *setup) collectWaiting(waiting []config.Feed, ask bool) error {
	w.out.gap()
	title, them := waitingTitle(len(waiting))
	fmt.Fprintf(w.out, "Your setup is saved. %s:\n\n", title)
	args := []string{"refresh"}
	var rows [][2]string
	for _, f := range waiting {
		c, _ := silver.CollectorNamed(f.Collector)
		does := "runs by itself"
		if asks := c.FirstAsks(); asks != "" {
			does = "needs you: " + asks
		}
		rows = append(rows, [2]string{f.Name(), does})
		if !slices.Contains(args, f.Collector) {
			args = append(args, f.Collector)
		}
	}
	// What needs a person comes first, as refresh runs it.
	slices.SortStableFunc(rows, func(a, b [2]string) int {
		return cmp.Compare(btoi(a[1] == "runs by itself"), btoi(b[1] == "runs by itself"))
	})
	refresh := "refresh"
	for _, s := range w.turnedOn {
		rows = append(rows, [2]string{s.name, "starts at the end"})
		args = append(args, "--start", s.command)
		if s.wasOff {
			refresh += " --start " + s.command
		}
	}
	w.turnedOn = nil
	wide := 0
	for _, r := range rows {
		wide = max(wide, utf8.RuneCountInString(r[0]))
	}
	for i, r := range rows {
		fmt.Fprintf(w.out, "  %2d  %-*s  %s\n", i+1, wide, r[0], w.out.Help(r[1]))
	}
	w.out.gap()
	again := w.cmd(refresh)
	if ask {
		w.out.say("This takes one command. If you stop it, run it again: it goes on from there.")
		w.out.command(again)
		yes, err := w.p.yesNo("Collect "+them+" now?", true)
		if err != nil && !errors.Is(err, errQuit) {
			return err
		}
		if yes && err == nil {
			if started, _ := w.runNow(args); !started {
				w.out.command(again)
			}
			return nil
		}
		w.out.say("When you are ready, run the command above.")
		return nil
	}
	w.out.say("To collect %s, run this command in the terminal. If you stop it, run it again: it goes on from there.", them)
	w.out.command(again)
	return nil
}

// runNow runs the command args on the computer (Actions.Run), past the
// screen. A command that ran and failed said why itself (CommandFailed);
// for one that did not start, runNow says why.
func (w *setup) runNow(args []string) (started bool, err error) {
	w.out.gap()
	err = w.opts.Actions.Run(args)
	w.out.outside()
	var failed *CommandFailed
	if err != nil && !errors.As(err, &failed) {
		w.out.fail("It did not start: %s", err.Error())
		return false, err
	}
	return true, err
}

// waitingTitle says that n sources have no data yet, and is the word
// that stands for them in the next sentence.
func waitingTitle(n int) (title, them string) {
	if n == 1 {
		return "One source has no data yet", "it"
	}
	return strconv.Itoa(n) + " sources have no data yet", "them"
}

func btoi(b bool) int {
	if b {
		return 1
	}
	return 0
}

// server is the dashboards or the MCP server: how a sentence names it,
// the command that runs it (`wealthdb <command> start`), and whether the
// config had it turned off before this run turned it on.
type server struct {
	name, command string
	wasOff        bool
}

// startServers offers to start each server this run turned on. One that
// is not started, or whose start failed, stays for the to-do block.
func (w *setup) startServers() error {
	left := w.turnedOn
	w.turnedOn = nil
	for i, s := range left {
		yes, err := w.p.yesNo("Start "+s.name+" now?", true)
		if err != nil {
			w.turnedOn = append(w.turnedOn, left[i:]...)
			if errors.Is(err, errQuit) {
				return nil
			}
			return err
		}
		if yes {
			_, err = w.runNow([]string{s.command, "start"})
		}
		if !yes || err != nil {
			w.turnedOn = append(w.turnedOn, s)
		}
	}
	return nil
}

// todo are the commands this setup leaves to run. While a wizard step
// has no answer, the setup itself comes first. While a source has no
// data, `wealthdb refresh` makes the database and loads (collectWaiting);
// else the block names the database's creation where there is none, and
// the load while a source with a data file is not loaded. A source whose
// file no collector writes and that is not there calls for no load. Then
// come the setup's own banks section while an exchange-rate source is
// needed (fxHint), the servers turned on and not started, and what else
// this run's changes call for (setup.then).
func (w *setup) todo() []step {
	var steps []step
	if !w.answered() {
		steps = append(steps, step{w.cmd("config"), "Goes on with the setup: a step has no answer yet."})
	} else if es, err := w.entries(); err == nil {
		loaded := w.loaded()
		unloaded := slices.ContainsFunc(es, func(e entry) bool {
			return !loaded[e.src.ID] && slices.ContainsFunc(e.feeds, config.Feed.Collected)
		})
		if len(config.Waiting(feedsOf(es))) == 0 {
			if !w.goldExists() {
				steps = append(steps, step{w.cmd("init"), "Creates the database."})
			}
			if unloaded {
				steps = append(steps, step{w.cmd("load -a"), loadDoes})
			}
		}
		if fx, ok := FXSource(); ok && w.fxHint(es) != "" {
			steps = append(steps, step{w.cmd("config banks"), strings.Join(wrap(
				"Adds "+fx.Display+", so that the reports can convert amounts in another currency.", todoWidth), "\n")})
		}
	}
	for _, s := range w.turnedOn {
		steps = append(steps, step{w.cmd(s.command + " start"), "Starts " + s.name + "."})
	}
	return append(steps, w.then...)
}

// loadDoes is what `wealthdb load -a` does, as a to-do block says it.
const loadDoes = "Brings the database of every source into the one database that\nthe reports read."

// cmd is the engine command args as this run names it (Options.command).
func (w *setup) cmd(args string) string { return w.opts.command(args) }

// thenRun adds a command to setup.then, once.
func (w *setup) thenRun(s step) {
	if !slices.ContainsFunc(w.then, func(t step) bool { return t.command == s.command }) {
		w.then = append(w.then, s)
	}
}

// answered says each wizard step holds an answer: a currency, a source,
// and a web and an mcp member, on or off.
func (w *setup) answered() bool {
	d := w.store.doc
	return d.Has("default_currency") && d.Len("silver_sources") > 0 && d.Has("web") && d.Has("mcp")
}

// header names the file and the data folder.
func (w *setup) header() {
	w.out.title("wealthdb config")
	fmt.Fprintf(w.out, "Config file:  %s\n", w.store.path)
	fmt.Fprintf(w.out, "Data folder:  %s\n", w.opts.DataRoot)
}

// wizard walks the four basic steps, then shows the setup (finish).
func (w *setup) wizard() error {
	w.walking = true
	defer func() { w.walking = false }()
	w.header()
	w.out.gap()
	w.out.help("Every answer is saved at once. Press Enter to keep the value in brackets.\n"+
		"Type q to stop; %s goes on from there.", w.cmd("config"))
	steps := basicSections[:4]
	for i, sec := range steps {
		w.out.title(fmt.Sprintf("Step %d of %d: %s", i+1, len(steps), sec.title))
		var err error
		switch sec.title {
		case "Dashboards":
			err = w.editWeb(false)
		case "MCP server":
			err = w.editMCP(false)
		default:
			err = sec.edit(w)
		}
		if err != nil {
			return err
		}
	}
	return w.finish()
}

// finish shows the saved setup and makes the database where there is
// none.
func (w *setup) finish() error {
	w.out.title("Your setup:")
	for _, sec := range basicSections {
		fmt.Fprintf(w.out, "  %-18s %s\n", sec.title, sec.summary(w))
	}
	if w.goldExists() || w.opts.Actions.Init == nil {
		return nil
	}
	w.out.gap()
	err := w.opts.Actions.Init()
	w.out.outside()
	return err
}

func feedsOf(es []entry) [][]config.Feed {
	out := make([][]config.Feed, len(es))
	for i, e := range es {
		out[i] = e.feeds
	}
	return out
}

// Next is the one line a command ends with that has one command after
// it.
func Next(p Palette, command string) string {
	return "\nNext: " + p.Cmd(command) + "\n"
}

// menuItem is one line of the menu: a section, walking the wizard, or
// the check of the file. group is the heading it stands under.
type menuItem struct {
	title, value, group string
	open                func() error
}

func (w *setup) menuItems() []menuItem {
	var out []menuItem
	walk := menuItem{title: "Walk through the basic setup again", group: groupBasic, open: w.wizard}
	for _, sec := range sections() {
		// The walk closes the basic group.
		if sec.group != groupBasic && walk.open != nil {
			out = append(out, walk)
			walk.open = nil
		}
		out = append(out, menuItem{title: sec.title, value: sec.summary(w), group: sec.group, open: func() error {
			w.out.title(sec.title)
			return sec.edit(w)
		}})
	}
	// The check of the file closes the last group.
	return append(out, menuItem{title: "Validate the config file", group: groupFile, open: func() error {
		w.out.title("Validate the config file")
		return w.validate()
	}})
}

// renderMenu is the menu's text: the items under the heading of their
// group, the line at cursor marked when raw. In a window of rows lines
// (0: any height) that the menu does not fit, the items around the
// marked line show, between notes that more stand above or below.
func (w *setup) renderMenu(items []menuItem, cursor int, raw bool, rows int) string {
	p := w.out.Palette
	var body []string
	at, group := 0, ""
	for i, it := range items {
		if it.group != group {
			if group != "" {
				body = append(body, "")
			}
			group = it.group
			body = append(body, " "+p.Title(group))
		}
		num, rest := fmt.Sprintf("%3d", i+1), it.title
		if it.value != "" {
			rest = fmt.Sprintf("%-28s %s", it.title, it.value)
		}
		if raw && i == cursor {
			// The marked line: a > before it, and in colors a bar of
			// reverse video across the menu's width.
			at = len(body)
			line := fmt.Sprintf(" > %s  %s", num, rest)
			if p.on {
				line = p.Mark(fmt.Sprintf("%-78s", line))
			}
			body = append(body, line)
			continue
		}
		body = append(body, fmt.Sprintf("   %s  %s", p.Key(num), rest))
	}
	body = append(body, "", "     "+p.Key("q")+"  Quit")
	// The config's path ends the first line, at column 65 when it is
	// short. A long one keeps its end, the part that tells two configs
	// apart, and stays within the screen's width, two spaces after the
	// title.
	const title = "wealthdb config"
	path := clipLeft(tilde(w.store.path), width-len(title)-2)
	gap := strings.Repeat(" ", max(50-utf8.RuneCountInString(path), 2))
	head := []string{p.Title(title) + p.Help(gap+path), ""}
	foot := []string{"", p.Help(" Every change is saved at once.")}
	if raw {
		foot[1] = p.Help(" Up/Down or a number move   Enter open   q quit   Every change is saved at once.")
	}
	// One line stays free for the cursor below the menu.
	if fit := rows - 1 - len(head) - len(foot); rows > 0 && fit >= 5 && len(body) > fit {
		start := min(max(at-fit/2, 0), len(body)-fit)
		clipped := append([]string(nil), body[start:start+fit]...)
		if start > 0 {
			clipped[0] = p.Help("        ... more above")
		}
		if start+fit < len(body) {
			clipped[fit-1] = p.Help("        ... more below")
		}
		body = clipped
	}
	return strings.Join(append(append(head, body...), foot...), "\n") + "\n"
}

// menu lists every section with its saved value and opens the one
// picked: by a typed number, or in raw mode by the arrows and Enter.
func (w *setup) menu() error {
	if w.opts.Terminal != nil {
		return w.rawMenu()
	}
	for {
		// The file may have been edited by hand since the menu was shown.
		_ = w.store.refresh()
		items := w.menuItems()
		w.out.gap()
		fmt.Fprint(w.out, w.renderMenu(items, 0, false, 0))
		ans, err := w.p.line("Type a number and press Enter, or q to quit: ")
		if err != nil {
			return quietQuit(err)
		}
		k, err := strconv.Atoi(ans)
		if err != nil || k < 1 || k > len(items) {
			w.out.fail("  Type a number from 1 to %d.", len(items))
			continue
		}
		if err := items[k-1].open(); err != nil {
			return err
		}
	}
}

// quietQuit is a quit from the menu itself: the normal way out, which
// needs no word on what is saved.
func quietQuit(err error) error {
	if errors.Is(err, errQuit) {
		return nil
	}
	return err
}

// rawMenu is the menu in raw mode. A section's editor runs with the
// terminal restored, and the menu comes back once it is read.
func (w *setup) rawMenu() error {
	cursor, typed := 0, 0
	for {
		_ = w.store.refresh()
		items := w.menuItems()
		restore, err := w.opts.Terminal.Raw()
		if err != nil {
			w.opts.Terminal = nil
			return w.menu()
		}
		open := -1
		for open < 0 {
			w.out.clear()
			text := w.renderMenu(items, cursor, true, w.opts.Terminal.Rows())
			fmt.Fprint(w.out, strings.ReplaceAll(text, "\n", "\r\n"))
			key, digit, err := readKey(w.in)
			if err != nil {
				restore()
				return err
			}
			switch key {
			case keyUp:
				cursor = (cursor + len(items) - 1) % len(items)
				typed = 0
			case keyDown:
				cursor = (cursor + 1) % len(items)
				typed = 0
			case keyDigit:
				typed = typed*10 + int(digit)
				if typed < 1 || typed > len(items) {
					typed = int(digit)
				}
				if typed >= 1 && typed <= len(items) {
					cursor = typed - 1
				}
			case keyEnter:
				open = cursor
				typed = 0
			case keyQuit, keyInterrupt, keyEOF:
				restore()
				fmt.Fprintln(w.out)
				return nil
			}
		}
		restore()
		w.out.clear()
		if err := items[open].open(); err != nil {
			return err
		}
		// The menu clears the screen. A section that ended at a prompt
		// was read; one that printed after the last answer waits for
		// Enter, unless all it printed is the confirmation of a change,
		// which the menu's summary shows too.
		if w.out.unread() {
			if _, err := w.p.line("Press Enter to go back to the menu: "); err != nil {
				return err
			}
		}
	}
}
