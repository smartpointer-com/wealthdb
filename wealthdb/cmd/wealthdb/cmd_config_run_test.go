package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/wizard"
)

// The setup's Run action runs a wealthdb command on the computer: the
// native engine only, as it stands for the default config and with
// `-c <config>` for a setup of its own, with the terminal's streams. It
// is told that the setup has listed what it collects. The program is the
// one this run was started by (WEALTHDB_ENTRY), else the one on the
// PATH. A command that ran and failed is a *wizard.CommandFailed; one
// that did not start is another error.
func TestHostRun(t *testing.T) {
	if hostRun(engineContainer, "", nil, nil, nil) != nil || hostRun("", "", nil, nil, nil) != nil {
		t.Error("an engine that is not the native one has a Run action")
	}

	bin := t.TempDir()
	stub := "#!/bin/sh\necho \"${0##*/} $*\"\n[ \"$WEALTHDB_REFRESH_LISTED\" = 1 ] || echo \"it lists the sources again\"\nread line && echo \"read $line\"\nexit ${STUB_RC:-0}\n"
	for _, name := range []string{"wealthdb", "started-by"} {
		if err := os.WriteFile(filepath.Join(bin, name), []byte(stub), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", bin)
	t.Setenv("WEALTHDB_ENTRY", "")
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(t.TempDir(), "config"))
	own := filepath.Join(t.TempDir(), "my setup", "wealthdb.cfg")

	for _, tc := range []struct{ name, config, entry, want string }{
		{"the default config", "", "", "wealthdb refresh viac\nread typed\n"},
		// The default config named by its path is the default config.
		{"the default config by its path", config.DefaultPath(), "", "wealthdb refresh viac\nread typed\n"},
		{"a setup of its own", own, "", "wealthdb -c " + own + " refresh viac\nread typed\n"},
		{"the program that started the run", "", filepath.Join(bin, "started-by"), "started-by refresh viac\nread typed\n"},
	} {
		t.Setenv("WEALTHDB_ENTRY", tc.entry)
		var out bytes.Buffer
		if err := hostRun(engineNative, tc.config, strings.NewReader("typed\n"), &out, &out)([]string{"refresh", "viac"}); err != nil {
			t.Fatalf("%s: %v", tc.name, err)
		}
		if got := out.String(); got != tc.want {
			t.Errorf("%s: %q, want %q", tc.name, got, tc.want)
		}
	}

	t.Setenv("WEALTHDB_ENTRY", "")
	t.Setenv("STUB_RC", "3")
	var out bytes.Buffer
	run := hostRun(engineNative, "", strings.NewReader(""), &out, &out)
	var failed *wizard.CommandFailed
	if err := run([]string{"refresh"}); !errors.As(err, &failed) || err.Error() != "exit status 3" {
		t.Errorf("a command that fails: %v", err)
	}
	t.Setenv("PATH", t.TempDir())
	if err := run([]string{"refresh"}); err == nil || errors.As(err, &failed) || err.Error() != "wealthdb is not on the PATH" {
		t.Errorf("no wealthdb on the PATH: %v", err)
	}
}

// runSignalEnv makes this test binary a helper process that runs
// the setup's signal watch, then a command that interrupts it
// (interruptDuringRun). A signal is per process, so a second
// process is the only honest way to send one.
const runSignalEnv = "WEALTHDB_TEST_RUN_SIGNAL"

// interruptDuringRun watches signals as the setup does, runs the
// wealthdb on the PATH and prints how it ended, then interrupts
// itself. It returns 0 only when that interrupt does not stop it.
func interruptDuringRun() int {
	stop := stopOnSignal(int(os.Stdin.Fd()), os.Stdout, wizard.Palette{}, "wealthdb config")
	defer stop()
	err := hostRun(engineNative, "", os.Stdin, os.Stdout, os.Stdout)([]string{"refresh"})
	fmt.Printf("run: %v\n", err)
	_ = syscall.Kill(os.Getpid(), syscall.SIGINT)
	time.Sleep(10 * time.Second)
	return 0
}

// An interrupt while the Run action runs a command is the command's: the
// setup goes on, and the command's failure comes back. Once the command
// is done, an interrupt stops the setup again. A hangup or a
// termination stops it at any time.
func TestAnInterruptDuringARunIsTheCommands(t *testing.T) {
	bin := t.TempDir()
	// The command is interrupted with the setup, as a terminal's Ctrl+C
	// does, and fails a moment later.
	stub := "#!/bin/sh\nkill -INT $PPID\nsleep 1\nexit 1\n"
	if err := os.WriteFile(filepath.Join(bin, "wealthdb"), []byte(stub), 0o755); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^$")
	cmd.Env = append(os.Environ(), runSignalEnv+"=1", "PATH="+bin+":/bin:/usr/bin")
	out, err := cmd.Output()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 130 {
		t.Fatalf("exit %v, want 130 from the interrupt after the command:\n%s", err, out)
	}
	if want := "run: exit status 1\n\n" + wizard.Stopped(wizard.Palette{}, "wealthdb config"); string(out) != want {
		t.Errorf("got\n%q\nwant\n%q", out, want)
	}

	running.Store(true)
	defer running.Store(false)
	if stops(os.Interrupt) || !stops(syscall.SIGTERM) || !stops(syscall.SIGHUP) {
		t.Error("while a command runs, an interrupt stops the setup, or a termination or hangup does not")
	}
}
