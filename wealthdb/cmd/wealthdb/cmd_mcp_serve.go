package main

import (
	"context"
	"database/sql"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"runtime/debug"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/smartpointer-com/wealthdb/wealthdb/internal/config"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/errs"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/gold"
	"github.com/smartpointer-com/wealthdb/wealthdb/internal/version"
)

func init() {
	register("mcp-serve", cmdMCPServe)
}

// insecureWarning is printed wherever auth is off: at start, in
// status, and in the server log.
const insecureWarning = "INSECURE: authentication is off; any process on this machine can read this household's finances."

// mcpServer serves the read-only reports as MCP tools. It holds no
// database handle: each call loads the config, opens gold read-only for
// the length of the call and closes it, so a `wealthdb load` waits at
// most one call and answers are as fresh as the last load.
type mcpServer struct {
	configPath string
	// privacy is the stdio session's redaction; over HTTP it is the
	// endpoint's, and each endpoint has its own mcpServer.
	privacy bool
	chars   int // default character budget of a result (max_chars)
	// duckdb is the configuration each read-only open passes DuckDB.
	duckdb map[string]string
	log    *slog.Logger
	now    func() time.Time
}

// defaultMCPChars is a result's character budget (max_chars) when
// neither --chars nor WEALTHDB_MCP_CHARS sets one.
const defaultMCPChars = 16000

func cmdMCPServe(ctx context.Context, g globalFlags, subargs []string, _ io.Reader, _, stderr io.Writer) error {
	fs := flag.NewFlagSet("wealthdb mcp-serve", flag.ContinueOnError)
	fs.SetOutput(stderr)
	stdio := fs.Bool("stdio", false, "serve one session on stdin/stdout")
	httpAddr := fs.String("http", "", "serve streamable HTTP on ADDR (e.g. :3300)")
	privacy := fs.Bool("privacy", false, "with --stdio: redact as -p does")
	auth := fs.String("auth", config.MCPAuthToken, "HTTP auth: token | none")
	tokenFile := fs.String("token-file", "", "file holding the bearer token (HTTP with --auth token)")
	insecure := fs.Bool("insecure", false, "acknowledge --auth none")
	var allowHosts hostList
	fs.Var(&allowHosts, "allow-host", "a Host besides loopback the HTTP server answers to (repeatable, or a comma list)")
	var untilReplaced repeated
	fs.Var(&untilReplaced, "until-replaced", "with --http: stop once the program at PATH is replaced or removed (repeatable)")
	chars := fs.Int("chars", envInt("WEALTHDB_MCP_CHARS", defaultMCPChars), "default characters per result")
	memLimit := fs.String("memory-limit", "2GB", "DuckDB memory_limit per open")
	threads := fs.Int("threads", 4, "DuckDB threads per open")
	tempDir := fs.String("temp-dir", "", "DuckDB spill directory (default: a folder of its own in $TMPDIR, removed at the end)")
	allInterfaces := fs.Bool("all-interfaces", false, "allow --http to listen beyond loopback (inside a container whose publish is loopback-only)")
	verbose := fs.Bool("v", false, "log filter values and other call detail at debug level")
	fs.Usage = func() { fmt.Fprintln(stderr, mcpServeUsage) }
	if err := parseFlags(fs, subargs, "mcp-serve"); err != nil {
		return err
	}
	if err := noPositionals(fs, "mcp-serve"); err != nil {
		return err
	}
	if *stdio == (*httpAddr != "") {
		return errs.Newf(errs.ExitUsage, "mcp-serve: pass exactly one of --stdio and --http ADDR")
	}
	if len(untilReplaced) > 0 && *stdio {
		return errs.Newf(errs.ExitUsage, "mcp-serve: --until-replaced applies to --http; a stdio session ends with its client")
	}
	if *privacy && !*stdio {
		return errs.Newf(errs.ExitUsage, "mcp-serve: --privacy applies to --stdio; over HTTP the /mcp/privacy endpoint redacts")
	}
	if *httpAddr != "" && !*allInterfaces && !loopbackAddr(*httpAddr) {
		return errs.Newf(errs.ExitUsage, "mcp-serve: --http %s listens beyond loopback; use 127.0.0.1:PORT, or pass --all-interfaces "+
			"where a container's publish keeps it on loopback, as 'wealthdb mcp start' does", *httpAddr)
	}
	if *chars < 1 {
		return errs.Newf(errs.ExitUsage, "mcp-serve: --chars must be 1 or more")
	}
	// The watched programs are identified before anything else runs, so
	// that one replaced during the start is not taken for the program.
	var replaced <-chan string
	if len(untilReplaced) > 0 {
		watchCtx, stopWatch := context.WithCancel(ctx)
		defer stopWatch()
		replaced = watchReplaced(watchCtx, untilReplaced, replacedEvery)
	}
	// The config is loaded per call, but a broken one should fail the
	// start, not the first question, and its notices show once, here.
	cfg, err := loadConfigAt(g.ConfigPath)
	if err != nil {
		return err
	}
	spill, removeSpill, err := spillDir(*tempDir, os.TempDir())
	if err != nil {
		return err
	}
	defer removeSpill()

	level := slog.LevelInfo
	if *verbose {
		level = slog.LevelDebug
	}
	s := &mcpServer{
		configPath: g.ConfigPath,
		privacy:    *privacy,
		chars:      *chars,
		duckdb: map[string]string{
			"memory_limit":   *memLimit,
			"threads":        strconv.Itoa(*threads),
			"temp_directory": spill,
		},
		// Logs go to stderr in both modes: on stdio, stdout is the
		// protocol.
		log: slog.New(slog.NewTextHandler(stderr, &slog.HandlerOptions{Level: level})),
		now: time.Now,
	}
	for _, n := range cfg.Notices() {
		s.log.Warn(n)
	}

	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM)
	defer stop()
	if *stdio {
		s.log.Info("serving MCP on stdio", "version", version.String(), "privacy", s.privacy)
		err := s.newServer(s.now()).Run(ctx, &mcp.StdioTransport{})
		if err != nil && !errors.Is(err, context.Canceled) && !errors.Is(err, io.EOF) {
			return err
		}
		return nil
	}

	var token string
	switch *auth {
	case config.MCPAuthToken:
		if *insecure {
			return errs.Newf(errs.ExitUsage, "mcp-serve: --insecure acknowledges --auth none; with a token it means nothing")
		}
		t, err := readToken(*tokenFile, s.log)
		if err != nil {
			return errs.Newf(errs.ExitUsage, "mcp-serve: %v", err)
		}
		token = t
	case config.MCPAuthNone:
		if !*insecure {
			return errs.Newf(errs.ExitUsage, "mcp-serve: --auth none serves the data to any local process; pass --insecure as well to mean it")
		}
		s.log.Warn(insecureWarning)
	default:
		return errs.Newf(errs.ExitUsage, "mcp-serve: --auth %q is not a mode (want token | none)", *auth)
	}
	return serveHTTP(ctx, s, *httpAddr, token, allowHosts, replaced)
}

// spillDir returns the DuckDB spill directory and what removes it. A
// directory named by --temp-dir is made if it is missing and kept. With
// none, the server takes a folder of its own in base, named uniquely and
// removed when the server ends: two servers, of one setup or of two
// accounts, never share one, as each container has a /tmp of its own.
func spillDir(named, base string) (string, func(), error) {
	if named != "" {
		if err := os.MkdirAll(named, 0o700); err != nil {
			return "", nil, errs.Newf(errs.ExitUsage, "mcp-serve: the DuckDB spill directory %q is not writable: %v", named, err)
		}
		return named, func() {}, nil
	}
	dir, err := os.MkdirTemp(base, "wealthdb-mcp-")
	if err != nil {
		return "", nil, errs.Newf(errs.ExitUsage, "mcp-serve: no DuckDB spill directory in %s: %v", base, err)
	}
	return dir, func() { _ = os.RemoveAll(dir) }, nil
}

// readToken reads the bearer token from path. A token readable by
// other users is served anyway, with a warning: the file's mode may be
// the bind mount's to decide.
func readToken(path string, log *slog.Logger) (string, error) {
	if path == "" {
		return "", errors.New("--auth token needs --token-file")
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("read the token: %w", err)
	}
	token := strings.TrimSpace(string(b))
	if len(token) < 16 {
		return "", fmt.Errorf("the token in %q is shorter than 16 characters", path)
	}
	if fi, err := os.Stat(path); err == nil && fi.Mode().Perm()&0o077 != 0 {
		log.Warn("the token file is readable by other users; chmod 600 it", "path", path)
	}
	return token, nil
}

// loopbackAddr reports whether a listen address names a loopback host.
// An empty host (":3300") listens on every interface.
func loopbackAddr(addr string) bool {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return false
	}
	if host == "localhost" {
		return true
	}
	ip := net.ParseIP(strings.Trim(host, "[]"))
	return ip != nil && ip.IsLoopback()
}

// envInt reads an integer environment default for a flag; a value that
// does not parse is ignored, and the flag's own validation reports a
// bad one given on the command line.
func envInt(name string, def int) int {
	if v, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return v
	}
	return def
}

// hostList is the repeatable --allow-host flag.
type hostList []string

func (h *hostList) String() string { return strings.Join(*h, ",") }

func (h *hostList) Set(v string) error {
	for _, x := range strings.Split(v, ",") {
		if x = strings.ToLower(strings.TrimSpace(x)); x != "" {
			*h = append(*h, x)
		}
	}
	return nil
}

// newServer builds the MCP server: the instructions dated today, the
// fourteen tools, and the guide resources. Each tool is registered with
// its own schema and parses its own arguments, so a small model's
// near-miss gets an answer that names the fix instead of a schema
// validator's message.
func (s *mcpServer) newServer(today time.Time) *mcp.Server {
	srv := mcp.NewServer(
		&mcp.Implementation{Name: "wealthdb", Title: "wealthdb", Version: version.String()},
		&mcp.ServerOptions{
			Instructions: s.instructions(today),
			// Tools and resources only. The tool list never changes
			// while a server runs, and the server sends no log
			// messages to the client.
			Capabilities: &mcp.ServerCapabilities{
				Tools:     &mcp.ToolCapabilities{},
				Resources: &mcp.ResourceCapabilities{},
			},
		})
	no := false
	for _, t := range s.tools() {
		srv.AddTool(&mcp.Tool{
			Name:        t.name,
			Title:       t.title,
			Description: t.description,
			InputSchema: toolSchema(t.params),
			Annotations: &mcp.ToolAnnotations{
				Title:           t.title,
				ReadOnlyHint:    true,
				IdempotentHint:  true,
				DestructiveHint: &no,
				OpenWorldHint:   &no,
			},
		}, s.handler(t))
	}
	s.addResources(srv)
	return srv
}

// handler runs one tool call. Every failure is a tool error the model
// can read and act on, never a protocol error.
func (s *mcpServer) handler(t toolSpec) mcp.ToolHandler {
	return func(ctx context.Context, req *mcp.CallToolRequest) (res *mcp.CallToolResult, err error) {
		// The SDK runs a handler in its own goroutine and does not
		// recover a panic, so one bad call would end the server and every
		// call in flight. A panic is a tool error instead, and logged.
		defer func() {
			if p := recover(); p != nil {
				s.log.Error("call panicked", "tool", t.name, "panic", fmt.Sprint(p), "stack", string(debug.Stack()))
				res, err = &mcp.CallToolResult{IsError: true,
					Content: []mcp.Content{&mcp.TextContent{Text: t.name + ": internal error; the server log has the detail"}}}, nil
			}
		}()
		start := time.Now()
		var raw []byte
		if req.Params != nil {
			raw = req.Params.Arguments
		}
		var a *toolArgs
		a, err = parseArgs(t.name, t.params, raw)
		var out toolOutput
		if err == nil {
			if t.family != nil {
				out, err = s.runFamily(ctx, t, a)
			} else {
				out, err = t.run(ctx, a)
			}
		}
		s.logCall(t.name, a, raw, out, err, time.Since(start))
		if err != nil {
			return &mcp.CallToolResult{
				IsError: true,
				Content: []mcp.Content{&mcp.TextContent{Text: s.scrubPaths(err.Error())}},
			}, nil
		}
		res = &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: out.text}}}
		if out.structured != nil {
			res.StructuredContent = out.structured
		}
		return res, nil
	}
}

// serverFailure is a failure of the config or the database rather than
// of what a call asked: its text quotes nothing the call sent, so the
// log keeps it whole (logCall).
type serverFailure struct{ error }

func (e serverFailure) Unwrap() error { return e.error }

// callRefused stands in the log for the text of a call's refusal.
const callRefused = "the arguments were refused"

// logCall records a call's shape — tool, view, which window bounds were
// given, format, outcome, duration — and never a cell value. What a call
// sent can name a merchant or an account, so the arguments, and a
// refusal, which quotes them, are logged at debug level only. raw are the
// arguments as sent, which stand for those that did not parse.
func (s *mcpServer) logCall(tool string, a *toolArgs, raw []byte, out toolOutput, err error, took time.Duration) {
	attrs := []any{"tool", tool, "ms", took.Milliseconds()}
	if a != nil {
		if v := a.str("view"); v != "" {
			attrs = append(attrs, "view", v)
		}
		var window []string
		for _, k := range []string{"from", "to", "as_of"} {
			if a.has(k) {
				window = append(window, k)
			}
		}
		if len(window) > 0 {
			attrs = append(attrs, "window", strings.Join(window, "+"))
		}
		if f := a.str("format"); f != "" {
			attrs = append(attrs, "format", f)
		}
	}
	detail := []any{"tool", tool, "args", string(raw)}
	if a != nil {
		detail[3] = a.values
	}
	if err != nil {
		text, failure := callRefused, serverFailure{}
		if errors.As(err, &failure) {
			text = s.scrubPaths(err.Error())
		} else {
			detail = append(detail, "error", s.scrubPaths(err.Error()))
		}
		s.log.Info("call failed", append(attrs, "error", text)...)
	} else {
		s.log.Info("call", append(attrs, "bytes", len(out.text))...)
	}
	s.log.Debug("call detail", detail...)
}

// goldMissing, goldStale and errGoldBusy are the gold-side failures a
// call can meet, each with the action that clears it. A command they
// name reads the server's config (commandFor); scrubPaths takes its
// path out before the message reaches the model.
func (s *mcpServer) goldMissing() error {
	return fmt.Errorf("there is no database yet: run '%s' and '%s' first",
		commandFor(s.configPath, "init"), commandFor(s.configPath, "load -a"))
}

func (s *mcpServer) goldStale() error {
	return fmt.Errorf("the MCP server is older than the database it reads; run '%s'", commandFor(s.configPath, "mcp restart"))
}

var (
	errGoldBusy = errors.New("the database is locked by another wealthdb command (a load, say); try again in a minute")
	// errConfigHidden stands in for a config error on the privacy
	// endpoint: validation messages quote the config, and the config
	// names accounts and portfolios.
	errConfigHidden = errors.New("wealthdb.cfg does not load; the server log has the reason")
)

// loadConfig reads the config for a call. On the privacy endpoint a
// failure is reported without its text, which the log keeps.
func (s *mcpServer) loadConfig() (*config.Config, error) {
	cfg, err := config.Load(s.configPath)
	if err != nil && s.privacy {
		s.log.Warn("the config does not load", "error", s.scrubPaths(err.Error()))
		err = errConfigHidden
	}
	if err != nil {
		return nil, serverFailure{err}
	}
	return cfg, nil
}

// withGold runs fn on a read-only gold handle opened for it alone and
// closed when it returns: a `wealthdb load` waits at most that long. An
// open that meets a writer retries on the write side's ladder before
// reporting gold busy. Its error is a serverFailure, but for one of fn's
// that refuses a name the call gave.
func (s *mcpServer) withGold(ctx context.Context, cfg *config.Config, fn func(*sql.DB) error) error {
	if _, err := os.Stat(cfg.GoldDB); errors.Is(err, os.ErrNotExist) {
		return serverFailure{s.goldMissing()}
	}
	db, err := retryGoldLock(ctx, func() (*sql.DB, error) { return gold.OpenReadOnlyWith(cfg.GoldDB, s.duckdb) })
	switch {
	case err == nil:
	case errors.Is(err, gold.ErrStaleBinary):
		return serverFailure{s.goldStale()}
	case isGoldLockConflict(err):
		return serverFailure{errGoldBusy}
	default:
		return serverFailure{fmt.Errorf("could not open the database: %w", err)}
	}
	defer db.Close()
	err = fn(db)
	var refusal *errs.ExitError
	if err == nil || errors.Is(err, gold.ErrUnknownBenchmark) || errors.As(err, &refusal) && refusal.Code == errs.ExitUsage {
		return err
	}
	return serverFailure{err}
}

// scrubPaths takes the config file's path and the paths it names out
// of a message bound for the model: a path names the machine's user and
// layout, and is no help to an answer. The longest path is replaced
// first, so a path that extends another (a gold file beside the config,
// named after it) keeps its own label.
func (s *mcpServer) scrubPaths(msg string) string {
	// The config's path also stands quoted in a command (commandFor):
	// in double quotes, or in single quotes that a single quote of its
	// own breaks in two.
	paths := map[string]string{s.configPath: "<config>", shellWord(s.configPath): "<config>"}
	if cfg, err := config.Load(s.configPath); err == nil {
		paths[cfg.GoldDB] = "<gold>"
		for _, src := range cfg.SilverSources {
			paths[src.Path] = "<silver " + src.ID + ">"
		}
	}
	order := make([]string, 0, len(paths))
	for p := range paths {
		if p != "" {
			order = append(order, p)
		}
	}
	sort.Slice(order, func(i, j int) bool { return len(order[i]) > len(order[j]) })
	for _, p := range order {
		msg = strings.ReplaceAll(msg, p, paths[p])
	}
	return msg
}

var mcpServeUsage = `usage: wealthdb mcp-serve --stdio [--privacy]
       wealthdb mcp-serve --http ADDR (--token-file FILE | --auth none --insecure) [--allow-host HOST]
                          [--all-interfaces] [--until-replaced PATH]

Serve the read-only reports to AI agents over the Model Context
Protocol. 'wealthdb mcp' runs this in a container and manages it; run it
directly only from a binary built on the host. Every call opens the
database read-only for its own length, so the answers are as fresh as
the last load and a load is never locked out for long.

--stdio serves one session on stdin and stdout, for a client that
starts the server itself. --http serves streamable HTTP with two
endpoints: /mcp with full data and /mcp/privacy with amounts,
identifiers and account names redacted. HTTP requires the bearer
token in the file --token-file names; --auth none turns it off and is
refused without --insecure. Requests must come with a loopback Host
(or one --allow-host names) and no foreign Origin.

--until-replaced PATH stops the HTTP server once the program at PATH
has been replaced or removed, by an upgrade or a build, so that a
service manager starts the new one. 'wealthdb mcp' passes the engine
and the command it was started by when launchd or systemd runs the
server.

Flags:
  --stdio               serve one session on stdin/stdout
  --http ADDR           serve streamable HTTP on ADDR, e.g. 127.0.0.1:3300
  --all-interfaces      let ADDR be beyond loopback, e.g. :3300 inside a container
                        whose publish is loopback-only (wealthdb mcp does this)
  --privacy             with --stdio: redact as -p does
  --token-file FILE     the bearer token (at least 16 characters)
  --auth token|none     HTTP authentication (default token)
  --insecure            acknowledge --auth none
  --allow-host HOST     answer to this Host as well as loopback (repeatable)
  --until-replaced PATH stop once the program at PATH is replaced or removed
                        (repeatable)
  --chars N             default characters per result, a call's max_chars
                        (default ` + strconv.Itoa(defaultMCPChars) + `, or WEALTHDB_MCP_CHARS)
  --memory-limit SIZE   DuckDB memory limit per call (default 2GB)
  --threads N           DuckDB threads per call (default 4)
  --temp-dir DIR        DuckDB spill directory (default: a folder of its own
                        in $TMPDIR, removed when the server ends)
  -v                    log call detail, filter values included`
