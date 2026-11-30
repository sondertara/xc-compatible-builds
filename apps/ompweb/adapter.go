package ompweb

import (
	"bytes"
	"context"
	"crypto/rand"
	_ "embed"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	sidecar "github.com/sondertara/xc-compatible-builds/shared/mygo-sidecar"
	"golang.org/x/crypto/scrypt"
)

//go:embed assets/icon.png
var embeddedIconPNG []byte

const (
	scryptLogN   = 15
	scryptN      = 1 << scryptLogN
	scryptR      = 8
	scryptP      = 1
	scryptSaltB  = 16
	scryptKeyLen = 32
)

// Options configures how the OmpWeb desktop adapter resolves paths and launches ompweb.
type Options struct {
	BackendPath string
	OmpBinPath  string
	PackageDir  string
}

// Adapter wraps the standalone ompweb binary for execution under shared/mygo-sidecar.
type Adapter struct {
	opts        Options
	password    string
	backendPath string
	loopbackURL string
	cleanupEnv  []string
	exeDirFn    func() (string, error)
}

// NewAdapter constructs an OmpWeb sidecar adapter with optional explicit path overrides.
func NewAdapter(opts Options) *Adapter {
	return &Adapter{
		opts:     opts,
		exeDirFn: defaultExecutableDir,
	}
}

// Meta implements sidecar.Adapter.
func (a *Adapter) Meta() sidecar.AppMeta {
	return sidecar.AppMeta{
		ID:              "com.ompweb.desktop",
		Name:            "OmpWeb",
		Width:           1400,
		Height:          880,
		MinWidth:        960,
		MinHeight:       620,
		BackgroundColor: "#0a0a0c",
		IconPNG:         embeddedIconPNG,
	}
}

// Prepare implements sidecar.Adapter by generating an ephemeral scrypt password hash and backend spec.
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

	pkgDir := ResolvePackageDir(a.opts.PackageDir, backendPath, exeDir)
	ompBin := ResolveOmpBinary(a.opts.OmpBinPath, backendPath, exeDir)

	pw, err := generateEphemeralPassword()
	if err != nil {
		return nil, fmt.Errorf("generate ephemeral password: %w", err)
	}
	pwHash, err := HashPasswordScrypt(pw)
	if err != nil {
		return nil, fmt.Errorf("hash ephemeral password: %w", err)
	}

	a.password = pw
	a.backendPath = backendPath
	a.loopbackURL = fmt.Sprintf("http://127.0.0.1:%d", port)

	portStr := strconv.Itoa(port)
	overrides := map[string]string{
		"NODE_ENV":              "production",
		"PORT":                  portStr,
		"OMP_WEB_PORT":          portStr,
		"OMP_WEB_HOSTNAME":      "127.0.0.1",
		"OMP_WEB_NO_OPEN":       "1",
		"OMP_WEB_PASSWORD_HASH": pwHash,
	}
	unsetKeys := []string{
		"OMP_WEB_PASSWORD",
		"OMP_WEB_TRUSTED_HEADER_SHA256",
		"OMP_WEB_TRUSTED_HEADER_SECRET",
		"OMP_WEB_HOST_DRAINED",
	}
	if pkgDir != "" {
		overrides["OMP_WEB_PACKAGE_DIR"] = pkgDir
	} else {
		unsetKeys = append(unsetKeys, "OMP_WEB_PACKAGE_DIR")
	}
	if ompBin != "" {
		overrides["OMP_WEB_OMP_BIN"] = ompBin
	} else {
		unsetKeys = append(unsetKeys, "OMP_WEB_OMP_BIN")
	}

	baseEnv := os.Environ()
	a.cleanupEnv = sidecar.MergeEnv(
		baseEnv,
		nil,
		"PORT",
		"OMP_WEB_PORT",
		"OMP_WEB_PASSWORD",
		"OMP_WEB_PASSWORD_HASH",
		"OMP_WEB_TRUSTED_HEADER_SHA256",
		"OMP_WEB_TRUSTED_HEADER_SECRET",
		"OMP_WEB_PACKAGE_DIR",
	)

	return &sidecar.BackendSpec{
		BinaryPath:   backendPath,
		Args:         []string{"-H", "127.0.0.1", "-p", portStr, "--no-open"},
		WorkDir:      resolveWorkDir(pkgDir),
		Env:          sidecar.MergeEnv(baseEnv, overrides, unsetKeys...),
		ReadyPath:    "/api/manifest",
		ReadyTimeout: 30 * time.Second,
	}, nil
}

// Authenticate implements sidecar.Adapter by exchanging the ephemeral password for an omp_web_session cookie.
func (a *Adapter) Authenticate(ctx context.Context, client *http.Client, baseURL string) ([]sidecar.AuthCookie, error) {
	if a.password == "" {
		return nil, errors.New("ephemeral password was not initialized; Prepare must be called first")
	}
	if client == nil {
		client = sidecar.NewLoopbackHTTPClient(5 * time.Second)
	}
	baseURL = strings.TrimRight(baseURL, "/")

	payload, err := json.Marshal(struct {
		Password string `json:"password"`
	}{
		Password: a.password,
	})
	if err != nil {
		return nil, err
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, baseURL+"/api/web-auth/session", bytes.NewReader(payload))
	if err != nil {
		return nil, fmt.Errorf("build login request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("post /api/web-auth/session: %w", err)
	}
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	_ = resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("login returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}

	var sessionToken string
	for _, c := range resp.Cookies() {
		if c.Name == "omp_web_session" && c.Value != "" {
			sessionToken = c.Value
			break
		}
	}
	if sessionToken == "" {
		return nil, errors.New("login succeeded without returning omp_web_session cookie")
	}

	checkReq, err := http.NewRequestWithContext(ctx, http.MethodGet, baseURL+"/api/manifest", nil)
	if err != nil {
		return nil, fmt.Errorf("build manifest check request: %w", err)
	}
	checkReq.AddCookie(&http.Cookie{Name: "omp_web_session", Value: sessionToken})

	checkResp, err := client.Do(checkReq)
	if err != nil {
		return nil, fmt.Errorf("get /api/manifest: %w", err)
	}
	checkBody, _ := io.ReadAll(io.LimitReader(checkResp.Body, 256*1024))
	_ = checkResp.Body.Close()

	if checkResp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("manifest check returned HTTP %d: %s", checkResp.StatusCode, strings.TrimSpace(string(checkBody)))
	}

	var manifest struct {
		StartURL string `json:"start_url"`
	}
	if err := json.Unmarshal(checkBody, &manifest); err != nil {
		return nil, fmt.Errorf("decode /api/manifest response: %w", err)
	}
	if manifest.StartURL != "/" {
		return nil, fmt.Errorf("unexpected /api/manifest start_url %q", manifest.StartURL)
	}

	return []sidecar.AuthCookie{
		{
			Name:     "omp_web_session",
			Value:    sessionToken,
			Domain:   "127.0.0.1",
			Path:     "/",
			HTTPOnly: true,
		},
	}, nil
}

// ValidateUISmoke implements sidecar.UISmokeValidator, asserting that the WebView loaded
// via the permanent `.localhost` virtual origin, bypassed login, and hydrated React past the static skeleton.
func (a *Adapter) ValidateUISmoke(report sidecar.UISmokeReport) error {
	expectedPrefix := "http://" + sidecar.VirtualHost(a.Meta().ID) + "/"
	if strings.TrimSpace(report.URL) != "" && !strings.HasPrefix(report.URL, expectedPrefix) {
		return fmt.Errorf("OmpWeb UI loaded unexpected origin %q (want prefix %q)", report.URL, expectedPrefix)
	}
	if report.PasswordInputCount > 0 || strings.Contains(strings.ToLower(report.Pathname), "login") {
		return fmt.Errorf(
			"OmpWeb UI landed on password/login view (pathname=%q, passwordInputs=%d); session cookie injection likely failed",
			report.Pathname,
			report.PasswordInputCount,
		)
	}
	if report.ElementCount < 15 || report.TextLength < 20 {
		return fmt.Errorf(
			"OmpWeb UI did not hydrate past static skeleton (elementCount=%d, textLength=%d)",
			report.ElementCount,
			report.TextLength,
		)
	}
	return nil
}

type hostControlStatus struct {
	PID        int    `json:"pid"`
	Executable string `json:"executable"`
}

// Cleanup implements sidecar.CleanupHook by stopping the detached local ompweb host daemon
// belonging to this desktop installation and removing the ephemeral loopback link.
func (a *Adapter) Cleanup(ctx context.Context) error {
	if a.backendPath == "" {
		return nil
	}

	var errs []error

	statusOut, statusErr := a.runHostCommand(ctx, "host", "status")
	if statusErr == nil {
		var status hostControlStatus
		if jsonErr := json.Unmarshal(statusOut, &status); jsonErr == nil && status.PID > 0 && status.PID != os.Getpid() {
			if executableMatches(status.PID, status.Executable, a.backendPath) {
				if err := stopProcessByPID(status.PID, 3*time.Second); err != nil {
					errs = append(errs, fmt.Errorf("stop ompweb host (pid %d): %w", status.PID, err))
				}
			}
		}
	}

	if a.loopbackURL != "" {
		if _, err := a.runHostCommand(ctx, "host", "logout", "--url", a.loopbackURL); err != nil {
			// Best-effort: host.json may have no entry if startup failed before local-bootstrap ran.
			_ = err
		}
	}

	return errors.Join(errs...)
}

func (a *Adapter) runHostCommand(ctx context.Context, args ...string) ([]byte, error) {
	cmdCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()

	cmd := exec.CommandContext(cmdCtx, a.backendPath, args...)
	if len(a.cleanupEnv) > 0 {
		cmd.Env = a.cleanupEnv
	}
	return cmd.Output()
}

func executableMatches(pid int, reportedExe, expectedBackend string) bool {
	expected := resolveRealPath(expectedBackend)
	if expected == "" {
		return false
	}

	candidate := strings.TrimSpace(reportedExe)
	if candidate == "" {
		if procExe, err := os.Readlink(fmt.Sprintf("/proc/%d/exe", pid)); err == nil {
			candidate = procExe
		}
	}
	if candidate == "" {
		return false
	}

	return resolveRealPath(candidate) == expected
}

func resolveRealPath(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return ""
	}
	if real, err := filepath.EvalSymlinks(abs); err == nil {
		return real
	}
	return abs
}

func stopProcessByPID(pid int, timeout time.Duration) error {
	if pid <= 0 {
		return nil
	}
	err := syscall.Kill(pid, syscall.SIGTERM)
	if errors.Is(err, syscall.ESRCH) {
		return nil
	}
	if err != nil {
		return err
	}

	if waitProcessExit(pid, timeout) {
		return nil
	}

	err = syscall.Kill(pid, syscall.SIGKILL)
	if errors.Is(err, syscall.ESRCH) {
		return nil
	}
	if err != nil {
		return err
	}

	if !waitProcessExit(pid, 1*time.Second) {
		return fmt.Errorf("process %d did not exit after SIGKILL", pid)
	}
	return nil
}

func waitProcessExit(pid int, timeout time.Duration) bool {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if isPIDGoneOrZombie(pid) {
			return true
		}
		time.Sleep(50 * time.Millisecond)
	}
	return isPIDGoneOrZombie(pid)
}

func isPIDGoneOrZombie(pid int) bool {
	if err := syscall.Kill(pid, 0); errors.Is(err, syscall.ESRCH) {
		return true
	}
	raw, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	if os.IsNotExist(err) || errors.Is(err, syscall.ESRCH) {
		return true
	}
	if err == nil {
		s := string(raw)
		if idx := strings.LastIndex(s, ") "); idx != -1 && idx+2 < len(s) {
			switch s[idx+2] {
			case 'Z', 'X', 'x':
				return true
			}
		}
	}
	return false
}

// HashPasswordScrypt formats a password in ompweb's exact `scrypt$15$8$1$<salt>$<digest>` format.
func HashPasswordScrypt(password string) (string, error) {
	if password == "" {
		return "", errors.New("password must not be empty")
	}
	var salt [scryptSaltB]byte
	if _, err := rand.Read(salt[:]); err != nil {
		return "", fmt.Errorf("read salt: %w", err)
	}
	digest, err := scrypt.Key([]byte(password), salt[:], scryptN, scryptR, scryptP, scryptKeyLen)
	if err != nil {
		return "", fmt.Errorf("derive scrypt key: %w", err)
	}
	return fmt.Sprintf(
		"scrypt$%d$%d$%d$%s$%s",
		scryptLogN,
		scryptR,
		scryptP,
		base64.RawURLEncoding.EncodeToString(salt[:]),
		base64.RawURLEncoding.EncodeToString(digest),
	), nil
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

// ResolveBackendBinary locates the ompweb executable from explicit override, OMPWEB_DESKTOP_BACKEND_BIN, or app layout.
func ResolveBackendBinary(explicit, exeDir string) (string, error) {
	if trimmed := strings.TrimSpace(explicit); trimmed != "" {
		abs, err := filepath.Abs(trimmed)
		if err != nil {
			return "", fmt.Errorf("resolve backend path %q: %w", trimmed, err)
		}
		if !isExecutableFile(abs) {
			return "", fmt.Errorf("specified ompweb binary is missing or not executable: %s", abs)
		}
		return abs, nil
	}

	if envBin := strings.TrimSpace(os.Getenv("OMPWEB_DESKTOP_BACKEND_BIN")); envBin != "" {
		abs, err := filepath.Abs(envBin)
		if err != nil {
			return "", fmt.Errorf("resolve OMPWEB_DESKTOP_BACKEND_BIN %q: %w", envBin, err)
		}
		if !isExecutableFile(abs) {
			return "", fmt.Errorf("OMPWEB_DESKTOP_BACKEND_BIN is missing or not executable: %s", abs)
		}
		return abs, nil
	}

	var candidates []string
	if exeDir != "" {
		candidates = []string{
			filepath.Clean(filepath.Join(exeDir, "..", "libexec", "ompweb", "ompweb")),
			filepath.Clean(filepath.Join(exeDir, "..", "libexec", "ompweb")),
			filepath.Join(exeDir, "ompweb"),
		}
	}
	for _, candidate := range candidates {
		if isExecutableFile(candidate) {
			return candidate, nil
		}
	}

	return "", fmt.Errorf("ompweb binary not found; checked %s", strings.Join(candidates, ", "))
}

// ResolvePackageDir locates the ompweb package directory containing dist/index.html, or "".
func ResolvePackageDir(explicit, backendPath, exeDir string) string {
	candidates := []string{
		strings.TrimSpace(explicit),
		strings.TrimSpace(os.Getenv("OMP_WEB_PACKAGE_DIR")),
	}
	if backendPath != "" {
		candidates = append(candidates, filepath.Dir(backendPath))
	}
	if exeDir != "" {
		candidates = append(candidates,
			filepath.Clean(filepath.Join(exeDir, "..", "libexec", "ompweb")),
			filepath.Clean(filepath.Join(exeDir, "..", "share", "ompweb")),
			exeDir,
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
		info, err := os.Stat(filepath.Join(abs, "dist", "index.html"))
		if err == nil && !info.IsDir() {
			return abs
		}
	}
	return ""
}

// ResolveOmpBinary locates the bundled or overridden ompweb-omp binary, or "" to let ompweb resolve it.
func ResolveOmpBinary(explicit, backendPath, exeDir string) string {
	candidates := []string{
		strings.TrimSpace(explicit),
		strings.TrimSpace(os.Getenv("OMP_WEB_OMP_BIN")),
	}
	if backendPath != "" {
		candidates = append(candidates, filepath.Join(filepath.Dir(backendPath), "ompweb-omp"))
	}
	if exeDir != "" {
		candidates = append(candidates,
			filepath.Clean(filepath.Join(exeDir, "..", "libexec", "ompweb", "ompweb-omp")),
			filepath.Join(exeDir, "ompweb-omp"),
		)
	}

	for _, candidate := range candidates {
		if candidate == "" {
			continue
		}
		abs, err := filepath.Abs(candidate)
		if err != nil {
			continue
		}
		if isExecutableFile(abs) {
			return abs
		}
	}
	return ""
}

func resolveWorkDir(pkgDir string) string {
	if home, err := os.UserHomeDir(); err == nil && home != "" {
		return home
	}
	if pkgDir != "" {
		return pkgDir
	}
	return os.TempDir()
}

func isExecutableFile(path string) bool {
	info, err := os.Stat(path)
	if err != nil || info.IsDir() {
		return false
	}
	return info.Mode()&0o111 != 0
}

func generateEphemeralPassword() (string, error) {
	var raw [32]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(raw[:]), nil
}
