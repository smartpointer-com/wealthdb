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

// The setup's Collect action runs a collect command on the computer: the
// native engine only, `wealthdb collect` for the default config and
// `wealthdb -c <config> collect` for a setup of its own, with the
// terminal's streams. It is told that the setup goes on by itself, so it
// names no next step. A command that fails, or is not on the PATH, is an
// error.
func TestHostCollect(t *testing.T) {
	if hostCollect(engineContainer, "", nil, nil, nil) != nil || hostCollect("", "", nil, nil, nil) != nil {
		t.Error("an engine that is not the native one has a Collect action")
	}

	bin := t.TempDir()
	stub := "#!/bin/sh\necho \"${0##*/} $*\"\n[ \"$WEALTHDB_SETUP_NEXT\" = 0 ] || echo \"it names the next steps\"\nread line && echo \"read $line\"\nexit ${STUB_RC:-0}\n"
	if err := os.WriteFile(filepath.Join(bin, "wealthdb"), []byte(stub), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(t.TempDir(), "config"))

	var out bytes.Buffer
	run := hostCollect(engineNative, "", strings.NewReader("typed\n"), &out, &out)
	if err := run([]string{"plaid", "setup", "--item", "chase"}); err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "wealthdb collect plaid setup --item chase\nread typed\n" {
		t.Errorf("default config: %q", got)
	}

	// The default config named by its path is the default config.
	out.Reset()
	if err := hostCollect(engineNative, config.DefaultPath(), strings.NewReader(""), &out, &out)([]string{"plaid", "setup"}); err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "wealthdb collect plaid setup\n" {
		t.Errorf("the default config by its path: %q", got)
	}

	own := filepath.Join(t.TempDir(), "my setup", "wealthdb.cfg")
	out.Reset()
	if err := hostCollect(engineNative, own, strings.NewReader(""), &out, &out)([]string{"plaid", "setup"}); err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "wealthdb -c "+own+" collect plaid setup\n" {
		t.Errorf("a setup of its own: %q", got)
	}

	t.Setenv("STUB_RC", "3")
	if err := run([]string{"plaid", "setup"}); err == nil || !strings.Contains(err.Error(), "exit status 3") {
		t.Errorf("a command that fails: %v", err)
	}
	t.Setenv("PATH", t.TempDir())
	if err := run([]string{"plaid"}); err == nil || err.Error() != "wealthdb is not on the PATH" {
		t.Errorf("no collect program: %v", err)
	}
}

// collectSignalEnv makes this test binary a helper process that runs
// the setup's signal watch, then a collect command that interrupts it
// (interruptDuringCollect). A signal is per process, so a second
// process is the only honest way to send one.
const collectSignalEnv = "WEALTHDB_TEST_COLLECT_SIGNAL"

// interruptDuringCollect watches signals as the setup does, runs the
// wealthdb on the PATH and prints how it ended, then interrupts
// itself. It returns 0 only when that interrupt does not stop it.
func interruptDuringCollect() int {
	stop := stopOnSignal(int(os.Stdin.Fd()), os.Stdout, wizard.Palette{}, "wealthdb config")
	defer stop()
	err := hostCollect(engineNative, "", os.Stdin, os.Stdout, os.Stdout)([]string{"plaid", "setup"})
	fmt.Printf("collect: %v\n", err)
	_ = syscall.Kill(os.Getpid(), syscall.SIGINT)
	time.Sleep(10 * time.Second)
	return 0
}

// An interrupt while the Collect action runs a command is the
// command's: the setup goes on, and the command's failure comes back,
// which the setup answers with the command that goes on from there. Once
// the command is done, an interrupt stops the setup again. A hangup or a
// termination stops it at any time.
func TestAnInterruptDuringACollectIsTheCommands(t *testing.T) {
	bin := t.TempDir()
	// The command is interrupted with the setup, as a terminal's Ctrl+C
	// does, and fails a moment later.
	stub := "#!/bin/sh\nkill -INT $PPID\nsleep 1\nexit 1\n"
	if err := os.WriteFile(filepath.Join(bin, "wealthdb"), []byte(stub), 0o755); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^$")
	cmd.Env = append(os.Environ(), collectSignalEnv+"=1", "PATH="+bin+":/bin:/usr/bin")
	out, err := cmd.Output()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 130 {
		t.Fatalf("exit %v, want 130 from the interrupt after the collect:\n%s", err, out)
	}
	if want := "collect: exit status 1\n\n" + wizard.Stopped(wizard.Palette{}, "wealthdb config"); string(out) != want {
		t.Errorf("got\n%q\nwant\n%q", out, want)
	}

	collecting.Store(true)
	defer collecting.Store(false)
	if stops(os.Interrupt) || !stops(syscall.SIGTERM) || !stops(syscall.SIGHUP) {
		t.Error("while a collect command runs, an interrupt stops the setup, or a termination or hangup does not")
	}
}
