package openidea

import (
	"context"
	"crypto/rand"
	_ "embed"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/sondertara/xc-compatible-builds/shared/mygo-sidecar"
)

//go:embed assets/icon.png
var embeddedIconPNG []byte

const (
	// authCookieName is the session/access cookie set by openidea-server --web.
	authCookieName = "openidea_token"
)

// Options configures how the OpenIDEA desktop adapter resolves paths and launches openidea-server.
type Options struct {
	BackendPath       string
	StaticDir         string
	DataDir           string
	ToolsDir          string
	Project           string
	PluginsDir        string
	BundledPluginsDir string
}

// Adapter wraps the upstream static musl openidea-server --web backend under shared/mygo-sidecar.
type Adapter struct {
	opts     Options
	token    string
	project  string
	exeDirFn func() (string, error)
}

// NewAdapter constructs an OpenIDEA sidecar adapter with optional explicit path overrides.
func NewAdapter(opts Options) *Adapter {
	return &Adapter{
		opts:     opts,
		exeDirFn: defaultExecutableDir,
	}
}

// Meta implements sidecar.Adapter.
func (a *Adapter) Meta() sidecar.AppMeta {
	return sidecar.AppMeta{
		ID:              "com.openidea.desktop",
		Name:            "OpenIDEA",
		Width:           1440,
		Height:          900,
		MinWidth:        1024,
		MinHeight:       640,
		BackgroundColor: "#1e1f22",
		IconPNG:         embeddedIconPNG,
	}
}

// Prepare implements sidecar.Adapter by generating an ephemeral token and backend spec.
func (a *Adapter) Prepare(_ context.Context, port int) (*sidecar.BackendSpec, error) {
	if port <= 0 || port > 65535 {
		return nil, fmt.Errorf("invalid loopback port %d", port)
	}

	exeDir, err := a.executableDir()
	if err != nil {
		return nil, err
	}

	backendPath, err := ResolveBackendBinary(a.opts.BackendPath, exeDir)
	if err != nil {
		return nil, err
	}

	dataDir, err := ResolveDataDir(a.opts.DataDir)
	if err != nil {
		return nil, err
	}

	staticDir, err := ResolveStaticDir(a.opts.StaticDir, exeDir)
	if err != nil {
		return nil, err
	}

	toolsDir := ResolveToolsDir(a.opts.ToolsDir, exeDir)

	pluginsDir, managePlugins, err := ResolvePluginsDir(a.opts.PluginsDir, dataDir)
	if err != nil {
		return nil, err
	}
	if managePlugins {
		bundledPluginsDir := ResolveBundledPluginsDir(a.opts.BundledPluginsDir, exeDir)
		if err := SeedBundledPlugins(bundledPluginsDir, pluginsDir); err != nil {
			return nil, fmt.Errorf("seed bundled plugins: %w", err)
		}
	}

	project, err := ResolveProject(a.opts.Project)
	if err != nil {
		return nil, err
	}

	token, err := generateEphemeralToken()
	if err != nil {
		return nil, fmt.Errorf("generate ephemeral token: %w", err)
	}
	a.token = token
	a.project = project

	args := []string{
		"--web",
		"--host", "127.0.0.1",
		"--port", strconv.Itoa(port),
		"--home", dataDir,
		"--web-dir", staticDir,
		"--token", token,
	}
	if project != "" {
		args = append(args, "--project", project)
	}

	overrides := map[string]string{}
	unsetKeys := []string{
		"OPENIDEA_WEB_TOKEN",
		"OPENIDEA_WEB_NO_AUTH",
		"OPENIDEA_WEB_ALLOWED_HOSTS",
		"OPENIDEA_HOST",
		"OPENIDEA_PORT",
		"OPENIDEA_BASE_PATH",
		"OPENIDEA_WEB_DIR",
		"OPENIDEA_WORKSPACE_DIR",
		"OPENIDEA_SERVER_HOME",
	}
	if pathValue := buildPathWithTools(os.Getenv("PATH"), toolsDir); pathValue != "" {
		overrides["PATH"] = pathValue
	}
	if pyPath := buildPythonPathWithTools(os.Getenv("PYTHONPATH"), toolsDir); pyPath != "" {
		overrides["PYTHONPATH"] = pyPath
	}
	if toolsDir != "" {
		overrides["OPENIDEA_TOOLS_DIR"] = toolsDir
	}
	overrides["OPENIDEA_PLUGINS_DIR"] = pluginsDir

	return &sidecar.BackendSpec{
		BinaryPath:   backendPath,
		Args:         args,
		WorkDir:      dataDir,
		Env:          sidecar.MergeEnv(os.Environ(), overrides, unsetKeys...),
		ReadyPath:    "/api/health",
		ReadyTimeout: 30 * time.Second,
	}, nil
}

// Authenticate implements sidecar.Adapter by redeeming the ephemeral token for an openidea_token cookie.
func (a *Adapter) Authenticate(ctx context.Context, client *http.Client, baseURL string) ([]sidecar.AuthCookie, error) {
	if a.token == "" {
		return nil, errors.New("ephemeral token was not initialized; Prepare must be called first")
	}
	if client == nil {
		client = sidecar.NewLoopbackHTTPClient(5 * time.Second)
	}
	baseURL = strings.TrimRight(baseURL, "/")

	noRedirect := *client
	noRedirect.CheckRedirect = func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}

	loginURL := baseURL + "/?token=" + url.QueryEscape(a.token)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, loginURL, nil)
	if err != nil {
		return nil, fmt.Errorf("build token login request: %w", err)
	}
	resp, err := noRedirect.Do(req)
	if err != nil {
		return nil, fmt.Errorf("get token login: %w", err)
	}
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	_ = resp.Body.Close()

	if resp.StatusCode != http.StatusFound && resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("token login returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}

	var cookieValue string
	for _, c := range resp.Cookies() {
		if c.Name == authCookieName && c.Value != "" {
			cookieValue = c.Value
			break
		}
	}
	if cookieValue == "" {
		return nil, errors.New("token login succeeded without an openidea_token cookie")
	}

	// Confirm the cookie opens the web IDE shell (not the token login page).
	checkReq, err := http.NewRequestWithContext(ctx, http.MethodGet, baseURL+"/", nil)
	if err != nil {
		return nil, fmt.Errorf("build authenticated check request: %w", err)
	}
	checkReq.AddCookie(&http.Cookie{Name: authCookieName, Value: cookieValue})
	checkResp, err := client.Do(checkReq)
	if err != nil {
		return nil, fmt.Errorf("get authenticated app shell: %w", err)
	}
	checkBody, _ := io.ReadAll(io.LimitReader(checkResp.Body, 64<<10))
	_ = checkResp.Body.Close()
	if checkResp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("authenticated app shell returned HTTP %d", checkResp.StatusCode)
	}
	html := string(checkBody)
	if !strings.Contains(html, `name="openidea-web"`) || !strings.Contains(html, `id="root"`) {
		return nil, errors.New("openidea_token cookie did not reach the OpenIDEA web shell")
	}

	return []sidecar.AuthCookie{
		{
			Name:     authCookieName,
			Value:    cookieValue,
			Domain:   "127.0.0.1",
			Path:     "/",
			HTTPOnly: true,
		},
	}, nil
}

// ValidateUISmoke implements sidecar.UISmokeValidator, asserting that the WebView loaded
// via the permanent `.localhost` virtual origin and entered the OpenIDEA workspace shell.
func (a *Adapter) ValidateUISmoke(report sidecar.UISmokeReport) error {
	expectedPrefix := "http://" + sidecar.VirtualHost(a.Meta().ID) + "/"
	if strings.TrimSpace(report.URL) != "" && !strings.HasPrefix(report.URL, expectedPrefix) {
		return fmt.Errorf("OpenIDEA UI loaded unexpected origin %q (want prefix %q)", report.URL, expectedPrefix)
	}
	if report.PasswordInputCount > 0 || strings.Contains(strings.ToLower(report.Pathname), "login") {
		return fmt.Errorf(
			"OpenIDEA UI landed on a login view (pathname=%q, passwordInputs=%d); session cookie injection likely failed",
			report.Pathname,
			report.PasswordInputCount,
		)
	}
	if report.ElementCount < 10 {
		return fmt.Errorf("OpenIDEA UI root appears unmounted (elementCount=%d)", report.ElementCount)
	}
	return nil
}

func (a *Adapter) executableDir() (string, error) {
	if a.exeDirFn != nil {
		return a.exeDirFn()
	}
	return defaultExecutableDir()
}

func defaultExecutableDir() (string, error) {
	exe, err := os.Executable()
	if err != nil {
		return "", fmt.Errorf("resolve current executable: %w", err)
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil {
		exe = resolved
	}
	return filepath.Dir(exe), nil
}

// ResolveBackendBinary locates openidea-server from explicit override, OPENIDEA_BACKEND_BIN, or app layout.
func ResolveBackendBinary(explicit, exeDir string) (string, error) {
	if trimmed := strings.TrimSpace(explicit); trimmed != "" {
		abs, err := filepath.Abs(trimmed)
		if err != nil {
			return "", fmt.Errorf("resolve backend path %q: %w", trimmed, err)
		}
		if !isExecutableFile(abs) {
			return "", fmt.Errorf("specified backend binary is missing or not executable: %s", abs)
		}
		return abs, nil
	}

	if envBin := strings.TrimSpace(os.Getenv("OPENIDEA_BACKEND_BIN")); envBin != "" {
		abs, err := filepath.Abs(envBin)
		if err != nil {
			return "", fmt.Errorf("resolve OPENIDEA_BACKEND_BIN %q: %w", envBin, err)
		}
		if !isExecutableFile(abs) {
			return "", fmt.Errorf("OPENIDEA_BACKEND_BIN is missing or not executable: %s", abs)
		}
		return abs, nil
	}

	var candidates []string
	if exeDir != "" {
		candidates = []string{
			filepath.Clean(filepath.Join(exeDir, "..", "libexec", "openidea-server")),
			filepath.Join(exeDir, "openidea-server"),
			filepath.Join(exeDir, "bin", "openidea-server"),
		}
	}
	for _, candidate := range candidates {
		if isExecutableFile(candidate) {
			return candidate, nil
		}
	}

	return "", fmt.Errorf("openidea-server not found; checked %s", strings.Join(candidates, ", "))
}

// ResolveStaticDir returns the frontend dist directory (must contain index.html).
func ResolveStaticDir(explicit, exeDir string) (string, error) {
	candidates := []string{strings.TrimSpace(explicit), strings.TrimSpace(os.Getenv("OPENIDEA_STATIC_DIR"))}
	if exeDir != "" {
		candidates = append(candidates,
			filepath.Clean(filepath.Join(exeDir, "..", "share", "openidea", "dist")),
			filepath.Join(exeDir, "dist"),
		)
	}
	for _, dir := range candidates {
		if dir == "" {
			continue
		}
		abs, err := filepath.Abs(dir)
		if err != nil {
			continue
		}
		info, err := os.Stat(filepath.Join(abs, "index.html"))
		if err == nil && !info.IsDir() {
			return abs, nil
		}
	}
	return "", fmt.Errorf("OpenIDEA frontend dist (with index.html) not found; checked %s", strings.Join(candidates, ", "))
}

// ResolveDataDir resolves and creates the isolated desktop OpenIDEA data directory.
func ResolveDataDir(explicit string) (string, error) {
	dir := strings.TrimSpace(explicit)
	if dir == "" {
		dir = strings.TrimSpace(os.Getenv("OPENIDEA_DATA_DIR"))
	}
	if dir == "" {
		xdgData := strings.TrimSpace(os.Getenv("XDG_DATA_HOME"))
		if xdgData == "" {
			home, err := os.UserHomeDir()
			if err != nil || home == "" {
				return "", fmt.Errorf("resolve user home directory for OpenIDEA data dir: %w", err)
			}
			xdgData = filepath.Join(home, ".local", "share")
		}
		dir = filepath.Join(xdgData, "com.openidea.desktop", "data")
	}

	abs, err := filepath.Abs(dir)
	if err != nil {
		return "", fmt.Errorf("resolve OpenIDEA data dir %q: %w", dir, err)
	}
	if err := os.MkdirAll(abs, 0o700); err != nil {
		return "", fmt.Errorf("create OpenIDEA data dir %q: %w", abs, err)
	}
	return abs, nil
}

// ResolveToolsDir returns the bundled Kylin LSP tool tree, or "" when absent.
func ResolveToolsDir(explicit, exeDir string) string {
	candidates := []string{strings.TrimSpace(explicit), strings.TrimSpace(os.Getenv("OPENIDEA_TOOLS_DIR"))}
	if exeDir != "" {
		candidates = append(candidates,
			filepath.Clean(filepath.Join(exeDir, "..", "share", "openidea", "tools")),
			filepath.Join(exeDir, "tools"),
		)
	}
	for _, dir := range candidates {
		if dir == "" {
			continue
		}
		abs, err := filepath.Abs(dir)
		if err != nil {
			continue
		}
		if info, err := os.Stat(abs); err == nil && info.IsDir() {
			return abs
		}
	}
	return ""
}

// ResolvePluginsDir resolves the directory exposed as OPENIDEA_PLUGINS_DIR. An
// explicit option or an existing OPENIDEA_PLUGINS_DIR environment variable is
// respected as user-managed (manage=false). Otherwise a writable per-app
// plugins directory is created under dataDir and manage=true tells Prepare to
// seed bundled offline plugins into it.
func ResolvePluginsDir(explicit, dataDir string) (string, bool, error) {
	if explicit != "" {
		dir, err := filepath.Abs(explicit)
		if err != nil {
			return "", false, fmt.Errorf("resolve OPENIDEA_PLUGINS_DIR: %w", err)
		}
		return dir, false, nil
	}
	if env := strings.TrimSpace(os.Getenv("OPENIDEA_PLUGINS_DIR")); env != "" {
		dir, err := filepath.Abs(env)
		if err != nil {
			return "", false, fmt.Errorf("resolve OPENIDEA_PLUGINS_DIR env: %w", err)
		}
		return dir, false, nil
	}
	if dataDir == "" {
		return "", false, errors.New("data directory is empty")
	}
	dir := filepath.Join(dataDir, "plugins")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", false, fmt.Errorf("create plugins directory %s: %w", dir, err)
	}
	return dir, true, nil
}

// ResolveBundledPluginsDir returns the bundled offline plugin tree shipped
// next to the desktop layout (<exeDir>/../share/openidea/plugins), or "" when
// absent.
func ResolveBundledPluginsDir(explicit, exeDir string) string {
	var candidates []string
	if explicit != "" {
		candidates = append(candidates, explicit)
	}
	if env := strings.TrimSpace(os.Getenv("OPENIDEA_BUNDLED_PLUGINS_DIR")); env != "" {
		candidates = append(candidates, env)
	}
	if exeDir != "" {
		candidates = append(candidates, filepath.Join(exeDir, "..", "share", "openidea", "plugins"))
	}
	for _, c := range candidates {
		abs, err := filepath.Abs(c)
		if err != nil {
			continue
		}
		if info, err := os.Stat(abs); err == nil && info.IsDir() {
			return abs
		}
	}
	return ""
}

// SeedBundledPlugins copies bundled offline plugins into targetDir without
// overwriting any plugin id that already exists there (preserving user
// installs, versions and grants). Each bundled plugin uses the installed
// layout <id>/<version>/... plus an active pointer file.
func SeedBundledPlugins(bundledDir, targetDir string) error {
	if bundledDir == "" {
		return nil
	}
	entries, err := os.ReadDir(bundledDir)
	if err != nil {
		return fmt.Errorf("read bundled plugins %s: %w", bundledDir, err)
	}
	if err := os.MkdirAll(targetDir, 0o755); err != nil {
		return fmt.Errorf("create plugins directory %s: %w", targetDir, err)
	}
	for _, entry := range entries {
		name := entry.Name()
		if !entry.IsDir() || strings.HasPrefix(name, ".") {
			continue
		}
		dest := filepath.Join(targetDir, name)
		if _, err := os.Stat(dest); err == nil {
			// Already installed (or user managed): never overwrite.
			continue
		} else if !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("inspect installed plugin %s: %w", dest, err)
		}
		src := filepath.Join(bundledDir, name)
		if err := copyPluginTree(src, dest); err != nil {
			_ = os.RemoveAll(dest)
			return fmt.Errorf("seed plugin %s: %w", name, err)
		}
	}
	return nil
}

func copyPluginTree(src, dst string) error {
	info, err := os.Lstat(src)
	if err != nil {
		return err
	}
	if info.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("symlink not allowed in bundled plugin: %s", src)
	}
	if info.IsDir() {
		if err := os.MkdirAll(dst, 0o755); err != nil {
			return err
		}
		entries, err := os.ReadDir(src)
		if err != nil {
			return err
		}
		for _, entry := range entries {
			if err := copyPluginTree(filepath.Join(src, entry.Name()), filepath.Join(dst, entry.Name())); err != nil {
				return err
			}
		}
		return nil
	}
	if !info.Mode().IsRegular() {
		return fmt.Errorf("unsupported bundled plugin file type: %s", src)
	}
	data, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	perm := info.Mode().Perm()
	if perm == 0 {
		perm = 0o644
	}
	return os.WriteFile(dst, data, perm)
}

// ResolveProject resolves the optional initial workspace directory.
func ResolveProject(explicit string) (string, error) {
	raw := strings.TrimSpace(explicit)
	if raw == "" {
		raw = strings.TrimSpace(os.Getenv("OPENIDEA_PROJECT"))
	}
	if raw == "" {
		return "", nil
	}
	abs, err := filepath.Abs(raw)
	if err != nil {
		return "", fmt.Errorf("resolve project path %q: %w", raw, err)
	}
	info, err := os.Stat(abs)
	if err != nil {
		return "", fmt.Errorf("project path %q: %w", abs, err)
	}
	if !info.IsDir() {
		return "", fmt.Errorf("project path is not a directory: %s", abs)
	}
	return abs, nil
}

func toolPathEntries(toolsDir string) []string {
	if toolsDir == "" {
		return nil
	}
	candidates := []string{
		filepath.Join(toolsDir, "bin"),
		filepath.Join(toolsDir, "js", "node_modules", ".bin"),
		filepath.Join(toolsDir, "py", "bin"),
	}
	var out []string
	for _, dir := range candidates {
		if info, err := os.Stat(dir); err == nil && info.IsDir() {
			out = append(out, dir)
		}
	}
	return out
}

func buildPathWithTools(existing, toolsDir string) string {
	entries := toolPathEntries(toolsDir)
	if len(entries) == 0 {
		return existing
	}
	seen := make(map[string]struct{})
	var parts []string
	add := func(p string) {
		p = strings.TrimSpace(p)
		if p == "" {
			return
		}
		if _, ok := seen[p]; ok {
			return
		}
		seen[p] = struct{}{}
		parts = append(parts, p)
	}
	for _, e := range entries {
		add(e)
	}
	for _, e := range filepath.SplitList(existing) {
		add(e)
	}
	return strings.Join(parts, string(os.PathListSeparator))
}

func buildPythonPathWithTools(existing, toolsDir string) string {
	if toolsDir == "" {
		return existing
	}
	pyDir := filepath.Join(toolsDir, "py")
	if info, err := os.Stat(pyDir); err != nil || !info.IsDir() {
		return existing
	}
	if strings.TrimSpace(existing) == "" {
		return pyDir
	}
	return pyDir + string(os.PathListSeparator) + existing
}

func isExecutableFile(path string) bool {
	info, err := os.Stat(path)
	if err != nil || info.IsDir() {
		return false
	}
	return info.Mode()&0o111 != 0
}

func generateEphemeralToken() (string, error) {
	var raw [32]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw[:]), nil
}
