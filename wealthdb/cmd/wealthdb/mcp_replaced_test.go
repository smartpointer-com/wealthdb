package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const tick = 5 * time.Millisecond

func writeProgram(t *testing.T, path, body string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(body), 0o755); err != nil {
		t.Fatal(err)
	}
}

// replacedWithin is the path watchReplaced sends within d, or "".
func replacedWithin(ch <-chan string, d time.Duration) string {
	select {
	case p := <-ch:
		return p
	case <-time.After(d):
		return ""
	}
}

func TestAnUnchangedProgramIsNeverTakenForAReplacedOne(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	engine := filepath.Join(dir, "engine")
	writeProgram(t, engine, "v1")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if p := replacedWithin(watchReplaced(ctx, []string{engine}, tick), 30*tick); p != "" {
		t.Errorf("an unchanged program counted as replaced: %s", p)
	}
}

func TestAProgramWrittenAgainOrGoneIsReplaced(t *testing.T) {
	t.Parallel()
	for name, change := range map[string]func(path string){
		// A package manager writes the new file beside the old one and
		// renames it over: another inode.
		"renamed over": func(path string) {
			writeProgram(t, path+".new", "v2")
			if err := os.Rename(path+".new", path); err != nil {
				t.Fatal(err)
			}
		},
		// The old version's folder removed after an upgrade.
		"removed": func(path string) {
			if err := os.Remove(path); err != nil {
				t.Fatal(err)
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			engine := filepath.Join(t.TempDir(), "engine")
			writeProgram(t, engine, "v1")
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			ch := watchReplaced(ctx, []string{engine}, tick)
			change(engine)
			if p := replacedWithin(ch, 100*tick); p != engine {
				t.Errorf("replaced = %q, want %q", p, engine)
			}
		})
	}
}

// Homebrew installs a version in a folder of its own and moves the link
// on PATH to it: the command leads to another file.
func TestACommandWhoseLinkMovesIsReplaced(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	for _, v := range []string{"v1", "v2"} {
		writeProgram(t, filepath.Join(dir, v), v)
	}
	entry := filepath.Join(dir, "wealthdb")
	if err := os.Symlink(filepath.Join(dir, "v1"), entry); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	ch := watchReplaced(ctx, []string{filepath.Join(dir, "v1"), entry}, tick)
	if err := os.Remove(entry); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(dir, "v2"), entry); err != nil {
		t.Fatal(err)
	}
	if p := replacedWithin(ch, 100*tick); p != entry {
		t.Errorf("replaced = %q, want the command %q", p, entry)
	}
}

// A program that appears where none was at the start counts too.
func TestAProgramThatAppearsIsReplaced(t *testing.T) {
	t.Parallel()
	engine := filepath.Join(t.TempDir(), "engine")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	ch := watchReplaced(ctx, []string{engine}, tick)
	writeProgram(t, engine, "v1")
	if p := replacedWithin(ch, 100*tick); p != engine {
		t.Errorf("replaced = %q, want %q", p, engine)
	}
}

// scripted is an identity source for watchIDs: one identity per check,
// the start's first, then the last one again.
type scripted struct {
	mu    sync.Mutex
	ids   []string
	calls int
}

func (s *scripted) id(string) fileID {
	s.mu.Lock()
	defer s.mu.Unlock()
	i := min(s.calls, len(s.ids)-1)
	s.calls++
	return fileID{target: s.ids[i]}
}

func (s *scripted) checks() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.calls
}

func TestAChangeCountsOnceItHoldsAtTwoChecks(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		ids    []string
		checks int // the check that fires, counting the start; 0 for none
	}{
		"replaced once":          {[]string{"v1", "v2", "v2"}, 3},
		"still being written":    {[]string{"v1", "v2", "v3", "v4", "v4"}, 5},
		"back as it started":     {[]string{"v1", "v2", "v1"}, 0},
		"changed back and again": {[]string{"v1", "v2", "v1", "v2", "v2"}, 5},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			s := &scripted{ids: c.ids}
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			p := replacedWithin(watchIDs(ctx, []string{"engine"}, tick, s.id), 40*tick)
			switch {
			case c.checks == 0 && p != "":
				t.Errorf("fired after %d checks, want never", s.checks())
			case c.checks > 0 && p != "engine":
				t.Errorf("never fired, want at check %d", c.checks)
			case c.checks > 0 && s.checks() != c.checks:
				t.Errorf("fired at check %d, want %d", s.checks(), c.checks)
			}
		})
	}
}

func TestTheHTTPServerStopsCleanlyWhenItsProgramIsReplaced(t *testing.T) {
	engine := filepath.Join(t.TempDir(), "engine")
	writeProgram(t, engine, "v1")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	replaced := watchReplaced(ctx, []string{engine}, tick)
	done := make(chan error, 1)
	go func() {
		done <- serveHTTP(context.Background(), newTestMCP("", false), "127.0.0.1:0",
			"a-token-of-sixteen-chars", nil, replaced)
	}()
	if err := os.Remove(engine); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err != nil {
			t.Errorf("serveHTTP = %v, want a clean stop", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the server kept running after its program was replaced")
	}
}

func TestUntilReplacedIsRefusedWithStdio(t *testing.T) {
	var stderr strings.Builder
	err := cmdMCPServe(context.Background(), globalFlags{}, []string{"--stdio", "--until-replaced", "/x"}, nil, nil, &stderr)
	if err == nil || !strings.Contains(err.Error(), "--until-replaced applies to --http") {
		t.Errorf("cmdMCPServe = %v, want the refusal", err)
	}
}
